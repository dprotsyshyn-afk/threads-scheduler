#!/usr/bin/env python3
"""Publish due posts from posts/queue.json to Threads.

Each run publishes every post whose status is "pending" and whose
scheduled_at is in the past. GitHub schedules can run late or be skipped,
so "due" means "at or before now", not "exactly now".

Usage:
  python scripts/poster.py            # publish due posts
  python scripts/poster.py --dry-run  # validate the queue, call nothing
  python scripts/poster.py --check    # verify each account's token (GET /me)
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "https://graph.threads.net/v1.0"
ROOT = Path(__file__).resolve().parent.parent
QUEUE = ROOT / "posts" / "queue.json"
ACCOUNTS = ROOT / "accounts.json"

TEXT_LIMIT = 500                 # Threads API: text posts are limited to 500 characters
IMAGE_MAX_BYTES = 8 * 1024 * 1024  # Threads API: 8 MB max
IMAGE_TYPES = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}
MAX_LATE = timedelta(hours=int(os.environ.get("MAX_LATE_HOURS", "6")))
STATUS_POLL_SECONDS = 10
STATUS_POLL_TRIES = 18           # up to 3 minutes waiting for a container
FIRST_WAIT_SECONDS = 30          # docs: wait ~30s on average before publishing
CAROUSEL_MIN, CAROUSEL_MAX = 2, 20  # Threads API: 2-20 carousel items
ALLOWED_STATUSES = {"pending", "posted", "failed", "skipped_late"}


class PostError(Exception):
    pass


def now_utc():
    return datetime.now(timezone.utc)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_queue(queue):
    tmp = QUEUE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(queue, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(QUEUE)


def text_length(text):
    """Conservative length: ASCII counts 1, every other character counts its
    UTF-8 bytes (the API counts emojis as their UTF-8 byte length)."""
    return sum(1 if ord(ch) < 128 else len(ch.encode("utf-8")) for ch in text)


def parse_time(value, post_id):
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise PostError(f"{post_id}: scheduled_at '{value}' is not an ISO date-time")
    if dt.tzinfo is None:
        raise PostError(f"{post_id}: scheduled_at '{value}' needs a time zone, e.g. +02:00 or Z")
    return dt.astimezone(timezone.utc)


def active(accounts):
    return {name: cfg for name, cfg in accounts.items() if cfg.get("enabled", True)}


def validate_post(post, accounts, seen_ids):
    pid = post.get("id")
    if not pid:
        raise PostError("a post has no id")
    if pid in seen_ids:
        raise PostError(f"{pid}: duplicate id")
    seen_ids.add(pid)
    if post.get("account") not in accounts:
        raise PostError(f"{pid}: unknown account '{post.get('account')}'")
    status = post.get("status", "pending")
    if status == "pending" and not accounts[post["account"]].get("enabled", True):
        raise PostError(f"{pid}: account '{post['account']}' is switched off in accounts.json")
    if status not in ALLOWED_STATUSES:
        raise PostError(f"{pid}: unknown status '{status}'")
    parse_time(post.get("scheduled_at"), pid)
    text = post.get("text", "")
    image = post.get("image")
    images = post.get("images")
    if image and images:
        raise PostError(f"{pid}: use either 'image' or 'images', not both")
    if images is not None:
        if not isinstance(images, list) or not CAROUSEL_MIN <= len(images) <= CAROUSEL_MAX:
            raise PostError(f"{pid}: 'images' must be a list of {CAROUSEL_MIN}-{CAROUSEL_MAX} images")
    if not text and not image and not images:
        raise PostError(f"{pid}: needs text, an image, or both")
    if text_length(text) > TEXT_LIMIT:
        raise PostError(f"{pid}: text is {text_length(text)} characters (counting emoji bytes), limit {TEXT_LIMIT}")
    topic = post.get("topic")
    if topic is not None:
        if not isinstance(topic, str) or not 1 <= len(topic) <= 50 or "." in topic or "&" in topic:
            raise PostError(f"{pid}: topic must be 1-50 characters without '.' or '&'")
    for img in ([image] if image else []) + (images or []):
        path = ROOT / img
        if not path.is_file():
            raise PostError(f"{pid}: image '{img}' not found in the repo")
        if path.suffix.lower() not in IMAGE_TYPES:
            raise PostError(f"{pid}: image '{img}' must be JPEG or PNG")
        if path.stat().st_size > IMAGE_MAX_BYTES:
            raise PostError(f"{pid}: image '{img}' is over 8 MB")


def validate_queue(queue, accounts):
    seen = set()
    errors = []
    for post in queue:
        try:
            validate_post(post, accounts, seen)
        except PostError as e:
            errors.append(str(e))
    return errors


def api(method, path, token, params=None):
    params = dict(params or {})
    params["access_token"] = token
    data = urllib.parse.urlencode(params).encode()
    url = f"{API}/{path}"
    if method == "GET":
        req = urllib.request.Request(f"{url}?{data.decode()}")
    else:
        req = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        raise PostError(f"HTTP {e.code} on {method} {path}: {body[:500]}")
    except urllib.error.URLError as e:
        raise PostError(f"network error on {method} {path}: {e.reason}")


def token_for(account, accounts):
    env = accounts[account]["token_secret"]
    token = os.environ.get(env)
    if not token:
        raise PostError(f"secret {env} is not set for {account}")
    return token


def whoami(account, accounts):
    """Return the Threads user id, and refuse to continue if the token
    belongs to a different profile than the queue says."""
    token = token_for(account, accounts)
    me = api("GET", "me", token, {"fields": "id,username"})
    if me.get("username", "").lower() != account.lower():
        raise PostError(f"token for {account} belongs to @{me.get('username')}; not posting")
    return me["id"], token


def wait_for_container(container_id, token):
    time.sleep(FIRST_WAIT_SECONDS)
    for _ in range(STATUS_POLL_TRIES):
        info = api("GET", container_id, token, {"fields": "status,error_message"})
        status = info.get("status")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise PostError(f"container {status}: {info.get('error_message', '')}")
        time.sleep(STATUS_POLL_SECONDS)
    raise PostError("container not ready after waiting; will not publish")


def image_url(path):
    repo = os.environ["GITHUB_REPOSITORY"]
    ref = os.environ.get("GITHUB_SHA", "main")
    return f"https://raw.githubusercontent.com/{repo}/{ref}/{urllib.parse.quote(path)}"


def publish(post, user_id, token):
    if post.get("images"):
        children = []
        for img in post["images"]:
            item = api("POST", f"{user_id}/threads", token, {
                "media_type": "IMAGE", "image_url": image_url(img), "is_carousel_item": "true"})
            wait_for_container(item["id"], token)
            children.append(item["id"])
        params = {"media_type": "CAROUSEL", "children": ",".join(children)}
        if post.get("text"):
            params["text"] = post["text"]
        if post.get("topic"):
            params["topic_tag"] = post["topic"]
        container = api("POST", f"{user_id}/threads", token, params)
        cid = container["id"]
        wait_for_container(cid, token)
        published = api("POST", f"{user_id}/threads_publish", token, {"creation_id": cid})
        return published["id"]
    params = {}
    if post.get("image"):
        params["media_type"] = "IMAGE"
        params["image_url"] = image_url(post["image"])
        if post.get("text"):
            params["text"] = post["text"]
    else:
        params["media_type"] = "TEXT"
        params["text"] = post["text"]
    if post.get("topic"):
        params["topic_tag"] = post["topic"]
    container = api("POST", f"{user_id}/threads", token, params)
    cid = container["id"]
    wait_for_container(cid, token)
    published = api("POST", f"{user_id}/threads_publish", token, {"creation_id": cid})
    return published["id"]


def run(dry_run):
    accounts = load_json(ACCOUNTS)
    queue = load_json(QUEUE)
    errors = validate_queue(queue, accounts)
    if errors:
        print("Queue has problems, nothing was posted:")
        for e in errors:
            print(f"  - {e}")
        return 1

    now = now_utc()
    due = [p for p in queue
           if p.get("status", "pending") == "pending"
           and parse_time(p["scheduled_at"], p["id"]) <= now]
    due.sort(key=lambda p: parse_time(p["scheduled_at"], p["id"]))
    print(f"{len(queue)} posts in queue, {len(due)} due now ({now.isoformat()})")
    if dry_run:
        for p in due:
            print(f"  would post {p['id']} to @{p['account']}")
        return 0

    identities = {}
    failures = 0
    for post in due:
        scheduled = parse_time(post["scheduled_at"], post["id"])
        if now - scheduled > MAX_LATE:
            post["status"] = "skipped_late"
            post["error"] = f"run started {now - scheduled} after scheduled time"
            print(f"  {post['id']}: skipped, too late")
            save_queue(queue)
            continue
        try:
            if post["account"] not in identities:
                identities[post["account"]] = whoami(post["account"], accounts)
            user_id, token = identities[post["account"]]
            media_id = publish(post, user_id, token)
            post["status"] = "posted"
            post["posted_at"] = now_utc().isoformat()
            post["threads_media_id"] = media_id
            post.pop("error", None)
            print(f"  {post['id']}: posted to @{post['account']} ({media_id})")
        except PostError as e:
            post["status"] = "failed"
            post["error"] = str(e)
            failures += 1
            print(f"  {post['id']}: FAILED - {e}")
        save_queue(queue)
    return 1 if failures else 0


def check():
    accounts = load_json(ACCOUNTS)
    failures = 0
    for name in accounts:
        if name not in active(accounts):
            print(f"@{name}: switched off, not checked")
    for account in active(accounts):
        try:
            user_id, _ = whoami(account, accounts)
            print(f"@{account}: token OK (user id {user_id})")
        except PostError as e:
            failures += 1
            print(f"@{account}: PROBLEM - {e}")
    return 1 if failures else 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        sys.exit(check())
    sys.exit(run(args.dry_run))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Pull Threads insights for every enabled account and save a report.

For each account it fetches, for the last N days (default 14):
- account totals (views, likes, replies, reposts, quotes, follower count);
- every own post and every own reply with its views, likes, replies,
  reposts, quotes and shares.

Writes reports/insights-YYYY-MM-DD.json and prints a short summary
(also appended to the GitHub job summary when run in Actions).

Needs the same token secrets as poster.py. The tokens must include the
threads_manage_insights permission (and threads_read_replies for replies);
without it the API answers with a permissions error, which is reported
per account instead of stopping the whole run.

Usage:
  python scripts/insights.py            # last 14 days
  python scripts/insights.py --days 30
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from poster import ACCOUNTS, PostError, active, api, load_json, whoami  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"
MEDIA_METRICS = "views,likes,replies,reposts,quotes,shares"
USER_METRICS = "views,likes,replies,reposts,quotes,followers_count"
LIST_FIELDS = "id,permalink,timestamp,text,media_type"


def list_items(user_id, token, edge, since):
    """Own posts (edge='threads') or own replies (edge='replies') since a date."""
    items, after = [], None
    for _ in range(20):  # hard stop: 20 pages x 50 items
        params = {"fields": LIST_FIELDS, "limit": 50, "since": int(since.timestamp())}
        if after:
            params["after"] = after
        page = api("GET", f"{user_id}/{edge}", token, params)
        items.extend(page.get("data", []))
        after = page.get("paging", {}).get("cursors", {}).get("after")
        if not after or not page.get("paging", {}).get("next"):
            break
    return items


def media_insights(media_id, token):
    data = api("GET", f"{media_id}/insights", token, {"metric": MEDIA_METRICS}).get("data", [])
    return {m["name"]: (m.get("values") or [{}])[0].get("value", m.get("total_value", {}).get("value"))
            for m in data}


def user_insights(user_id, token, since, until):
    data = api("GET", f"{user_id}/threads_insights", token, {
        "metric": USER_METRICS, "since": int(since.timestamp()), "until": int(until.timestamp()),
    }).get("data", [])
    out = {}
    for m in data:
        if "total_value" in m:
            out[m["name"]] = m["total_value"].get("value")
        elif m.get("values"):
            out[m["name"]] = sum(v.get("value", 0) for v in m["values"])
    return out


def collect(account, accounts, since, until):
    user_id, token = whoami(account, accounts)
    report = {"account": account, "user_id": user_id, "errors": []}
    try:
        report["totals"] = user_insights(user_id, token, since, until)
    except PostError as e:
        report["errors"].append(f"account totals: {e}")
    for edge, key in (("threads", "posts"), ("replies", "replies")):
        rows = []
        try:
            items = list_items(user_id, token, edge, since)
        except PostError as e:
            report["errors"].append(f"{key} list: {e}")
            items = []
        for it in items:
            row = {k: it.get(k) for k in ("id", "permalink", "timestamp", "media_type")}
            row["text"] = (it.get("text") or "")[:200]
            try:
                row.update(media_insights(it["id"], token))
            except PostError as e:
                row["error"] = str(e)[:300]
            rows.append(row)
        report[key] = rows
    return report


def summary(reports, days):
    lines = [f"## Threads insights, last {days} days", ""]
    for r in reports:
        lines.append(f"### @{r['account']}")
        if r.get("totals"):
            lines.append("Totals: " + ", ".join(f"{k} {v}" for k, v in r["totals"].items()))
        for key in ("posts", "replies"):
            rows = [x for x in r.get(key, []) if "error" not in x]
            rows.sort(key=lambda x: (x.get("views") or 0), reverse=True)
            lines.append(f"Top {key} by views ({len(r.get(key, []))} total):")
            for x in rows[:5]:
                lines.append(f"- {x.get('views', 0)} views, {x.get('likes', 0)} likes, "
                             f"{x.get('replies', 0)} replies: {x['text'][:80]!r} {x.get('permalink', '')}")
        for err in r.get("errors", []):
            lines.append(f"PROBLEM: {err}")
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=14)
    args = parser.parse_args()
    until = datetime.now(timezone.utc)
    since = until - timedelta(days=args.days)
    accounts = load_json(ACCOUNTS)
    reports, failures = [], 0
    for account in active(accounts):
        try:
            r = collect(account, accounts, since, until)
        except PostError as e:
            r = {"account": account, "errors": [str(e)]}
        failures += bool(r.get("errors"))
        reports.append(r)
    REPORTS.mkdir(exist_ok=True)
    out = REPORTS / f"insights-{until.date().isoformat()}.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"generated_at": until.isoformat(), "days": args.days, "accounts": reports},
                  f, ensure_ascii=False, indent=2)
        f.write("\n")
    text = summary(reports, args.days)
    print(text)
    print(f"Saved {out.relative_to(ROOT)}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text + "\n")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import poster  # noqa: E402

ACCOUNTS = {
    "sendthistoaparent": {"token_secret": "TOK_A"},
    "screenfreechildhoodclub": {"token_secret": "TOK_B"},
}


def iso(delta):
    return (poster.now_utc() + delta).isoformat()


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "posts").mkdir()
        (root / "images").mkdir()
        self.patches = [
            mock.patch.object(poster, "ROOT", root),
            mock.patch.object(poster, "QUEUE", root / "posts" / "queue.json"),
            mock.patch.object(poster, "ACCOUNTS", root / "accounts.json"),
            mock.patch.object(poster, "FIRST_WAIT_SECONDS", 0),
            mock.patch.object(poster.time, "sleep", lambda s: None),
            mock.patch.dict(os.environ, {"TOK_A": "a", "TOK_B": "b",
                                         "GITHUB_REPOSITORY": "o/r", "GITHUB_SHA": "abc"}),
        ]
        for p in self.patches:
            p.start()
        (root / "accounts.json").write_text(json.dumps(ACCOUNTS))
        self.root = root

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def write_queue(self, posts):
        (self.root / "posts" / "queue.json").write_text(json.dumps(posts))

    def read_queue(self):
        return json.loads((self.root / "posts" / "queue.json").read_text())

    def fake_api(self, username_by_token):
        calls = []

        def api(method, path, token, params=None):
            calls.append((method, path, params))
            if path == "me":
                return {"id": f"uid-{token}", "username": username_by_token[token]}
            if path.endswith("/threads"):
                return {"id": "container-1"}
            if path == "container-1":
                return {"status": "FINISHED"}
            if path.endswith("/threads_publish"):
                return {"id": "media-1"}
            raise AssertionError(path)
        return api, calls

    def test_posts_only_due_pending(self):
        self.write_queue([
            {"id": "due", "account": "sendthistoaparent", "scheduled_at": iso(timedelta(minutes=-5)), "text": "hi", "status": "pending"},
            {"id": "future", "account": "sendthistoaparent", "scheduled_at": iso(timedelta(hours=2)), "text": "later", "status": "pending"},
            {"id": "done", "account": "sendthistoaparent", "scheduled_at": iso(timedelta(hours=-1)), "text": "old", "status": "posted"},
        ])
        api, calls = self.fake_api({"a": "sendthistoaparent", "b": "screenfreechildhoodclub"})
        with mock.patch.object(poster, "api", api):
            self.assertEqual(poster.run(dry_run=False), 0)
        q = {p["id"]: p for p in self.read_queue()}
        self.assertEqual(q["due"]["status"], "posted")
        self.assertEqual(q["due"]["threads_media_id"], "media-1")
        self.assertEqual(q["future"]["status"], "pending")
        publishes = [c for c in calls if c[1].endswith("/threads_publish")]
        self.assertEqual(len(publishes), 1)

    def test_refuses_wrong_account_token(self):
        self.write_queue([
            {"id": "p", "account": "sendthistoaparent", "scheduled_at": iso(timedelta(minutes=-1)), "text": "hi"},
        ])
        api, calls = self.fake_api({"a": "someone_else", "b": "screenfreechildhoodclub"})
        with mock.patch.object(poster, "api", api):
            self.assertEqual(poster.run(dry_run=False), 1)
        self.assertEqual(self.read_queue()[0]["status"], "failed")
        self.assertFalse(any(c[1].endswith("/threads") for c in calls))

    def test_image_post_uses_raw_url(self):
        (self.root / "images" / "a.png").write_bytes(b"\x89PNG fake")
        self.write_queue([
            {"id": "img", "account": "screenfreechildhoodclub", "scheduled_at": iso(timedelta(minutes=-1)), "text": "caption", "image": "images/a.png"},
        ])
        api, calls = self.fake_api({"a": "sendthistoaparent", "b": "screenfreechildhoodclub"})
        with mock.patch.object(poster, "api", api):
            self.assertEqual(poster.run(dry_run=False), 0)
        create = [c for c in calls if c[1].endswith("/threads")][0]
        self.assertEqual(create[2]["media_type"], "IMAGE")
        self.assertEqual(create[2]["image_url"], "https://raw.githubusercontent.com/o/r/abc/images/a.png")
        self.assertNotIn("topic_tag", create[2])

    def test_too_late_is_skipped(self):
        self.write_queue([
            {"id": "old", "account": "sendthistoaparent", "scheduled_at": iso(timedelta(hours=-10)), "text": "hi"},
        ])
        api, calls = self.fake_api({"a": "sendthistoaparent", "b": "x"})
        with mock.patch.object(poster, "api", api):
            poster.run(dry_run=False)
        self.assertEqual(self.read_queue()[0]["status"], "skipped_late")
        self.assertEqual(calls, [])

    def test_validation_blocks_everything(self):
        self.write_queue([
            {"id": "ok", "account": "sendthistoaparent", "scheduled_at": iso(timedelta(minutes=-1)), "text": "fine"},
            {"id": "long", "account": "sendthistoaparent", "scheduled_at": iso(timedelta(minutes=-1)), "text": "x" * 501},
            {"id": "notz", "account": "sendthistoaparent", "scheduled_at": "2026-12-28T10:00:00", "text": "hi"},
            {"id": "badacc", "account": "nobody", "scheduled_at": iso(timedelta(minutes=-1)), "text": "hi"},
        ])
        api, calls = self.fake_api({"a": "sendthistoaparent", "b": "x"})
        with mock.patch.object(poster, "api", api):
            self.assertEqual(poster.run(dry_run=False), 1)
        self.assertEqual(calls, [])
        self.assertTrue(all(p.get("status", "pending") == "pending" for p in self.read_queue()))

    def test_switched_off_account(self):
        accounts = dict(ACCOUNTS)
        accounts["screenfreechildhoodclub"] = {"token_secret": "TOK_B", "enabled": False}
        (self.root / "accounts.json").write_text(json.dumps(accounts))
        self.write_queue([
            {"id": "off", "account": "screenfreechildhoodclub", "scheduled_at": iso(timedelta(minutes=-1)), "text": "hi"},
        ])
        api, calls = self.fake_api({"a": "sendthistoaparent", "b": "screenfreechildhoodclub"})
        with mock.patch.object(poster, "api", api):
            self.assertEqual(poster.run(dry_run=False), 1)
            self.assertEqual(calls, [])
            self.write_queue([])
            self.assertEqual(poster.check(), 0)
        self.assertEqual([c[1] for c in calls], ["me"])

    def test_carousel_items_then_carousel_then_publish(self):
        for n in ("s1.jpg", "s2.jpg", "s3.jpg"):
            (self.root / "images" / n).write_bytes(b"fake")
        self.write_queue([
            {"id": "car", "account": "screenfreechildhoodclub", "scheduled_at": iso(timedelta(minutes=-1)),
             "text": "caption", "topic": "Parenting Threads", "images": ["images/s1.jpg", "images/s2.jpg", "images/s3.jpg"]},
        ])
        counter = {"n": 0}
        calls = []

        def api(method, path, token, params=None):
            calls.append((method, path, params))
            if path == "me":
                return {"id": "uid", "username": "screenfreechildhoodclub"}
            if path.endswith("/threads"):
                counter["n"] += 1
                return {"id": f"c{counter['n']}"}
            if path.startswith("c"):
                return {"status": "FINISHED"}
            if path.endswith("/threads_publish"):
                return {"id": "media-car"}
            raise AssertionError(path)
        with mock.patch.object(poster, "api", api):
            self.assertEqual(poster.run(dry_run=False), 0)
        creates = [c[2] for c in calls if c[1].endswith("/threads")]
        self.assertEqual(len(creates), 4)
        for item, name in zip(creates[:3], ("s1", "s2", "s3")):
            self.assertEqual(item["is_carousel_item"], "true")
            self.assertEqual(item["image_url"], f"https://raw.githubusercontent.com/o/r/abc/images/{name}.jpg")
            self.assertNotIn("text", item)
            self.assertNotIn("topic_tag", item)
        self.assertEqual(creates[3], {"media_type": "CAROUSEL", "children": "c1,c2,c3", "text": "caption", "topic_tag": "Parenting Threads"})
        publish = [c for c in calls if c[1].endswith("/threads_publish")][0]
        self.assertEqual(publish[2], {"creation_id": "c4"})
        self.assertEqual(self.read_queue()[0]["status"], "posted")

    def test_carousel_validation(self):
        (self.root / "images" / "s1.jpg").write_bytes(b"fake")
        bad = [
            {"id": "one", "images": ["images/s1.jpg"]},
            {"id": "missing", "images": ["images/s1.jpg", "images/nope.jpg"]},
            {"id": "both", "image": "images/s1.jpg", "images": ["images/s1.jpg", "images/s1.jpg"]},
            {"id": "many", "images": ["images/s1.jpg"] * 21},
            {"id": "dot", "text": "hi", "topic": "Mr. Rogers"},
            {"id": "long", "text": "hi", "topic": "x" * 51},
        ]
        for b in bad:
            b.update(account="screenfreechildhoodclub", scheduled_at=iso(timedelta(minutes=-1)))
        errors = poster.validate_queue(bad, ACCOUNTS)
        self.assertEqual(len(errors), 6)

    def test_emoji_counts_bytes(self):
        self.assertEqual(poster.text_length("ab"), 2)
        self.assertEqual(poster.text_length("😀"), 4)


if __name__ == "__main__":
    unittest.main()

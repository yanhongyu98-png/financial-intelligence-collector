"""Review decisions survive collection and preserve earlier decisions."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from fincollect import brief_review, store
from fincollect.cli import main


class BriefReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "collector.sqlite3"
        self.db = store.connect(self.path)
        with self.db:
            for change, candidate in (("baseline", True), ("new", True),
                                      ("new", False), ("updated", True)):
                number = self.db.execute("SELECT COUNT(*) FROM discovery_events").fetchone()[0] + 1
                item = {"title": f"Policy outlook {number}", "url": f"https://example.org/post/{number}",
                        "source_id": "official-remarks", "published_at": "2026-12-01",
                        "change": change, "brief_candidate": candidate, "brief_priority": "high",
                        "brief_selection_reasons": ["title_topic:monetary_policy"]}
                self.db.execute("INSERT INTO discovery_events(run_id,payload) VALUES (?,?)",
                                ("trial", json.dumps(item)))

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def test_queue_pages_candidates_and_appends_review_history(self):
        first = brief_review.queue(self.db, limit=1)
        self.assertEqual([i["event_id"] for i in first["items"]], [2])
        self.assertEqual(first["next_after"], 2)
        self.assertEqual([i["event_id"] for i in brief_review.queue(self.db, after=2)["items"]], [4])
        args = dict(event_id=2, decision="approved", reason="Original page confirms a material policy view",
                    original_url="https://example.org/post/2", reviewer="analyst")
        first_review = brief_review.record(self.db, **args)
        self.assertEqual(first_review["status"], "recorded")
        self.assertEqual(brief_review.record(self.db, **args)["status"], "already_recorded")
        self.assertEqual([i["event_id"] for i in brief_review.queue(self.db, status="approved")["items"]], [2])
        self.assertEqual([i["event_id"] for i in brief_review.queue(self.db)["items"]], [4])
        revised = brief_review.record(self.db, **{**args, "decision": "rejected", "reason": "Original context is immaterial"})
        self.assertGreater(revised["review_id"], first_review["review_id"])
        self.assertEqual([i["event_id"] for i in brief_review.queue(self.db, status="rejected")["items"]], [2])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM brief_reviews").fetchone()[0], 2)
        self.assertEqual(brief_review.summary(self.db), {"records": 2, "reviewed_events": 1,
                                                         "approved_current": 0, "rejected_current": 1})

    def test_rejects_baseline_and_mismatched_original(self):
        with self.assertRaisesRegex(ValueError, "Only new/updated"):
            brief_review.record(self.db, event_id=1, decision="approved", reason="Read page",
                                original_url="https://example.org/post/1", reviewer="analyst")
        with self.assertRaisesRegex(ValueError, "Original URL"):
            brief_review.record(self.db, event_id=2, decision="approved", reason="Read page",
                                original_url="https://example.org/post/3", reviewer="analyst")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM brief_reviews").fetchone()[0], 0)

    def test_cli_queue_and_review_use_existing_collector(self):
        self.db.close()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["--db", str(self.path), "brief-queue"]), 0)
        self.assertEqual([i["event_id"] for i in json.loads(output.getvalue())["items"]], [2, 4])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["--db", str(self.path), "brief-review", "--event-id", "2",
                                   "--decision", "approved", "--reason", "Original page checked",
                                   "--original-url", "https://example.org/post/2",
                                   "--reviewer", "analyst"]), 0)
        self.assertEqual(json.loads(output.getvalue())["decision"], "approved")
        self.db = store.connect(self.path)
        self.assertEqual(brief_review.queue(self.db, status="approved")["items"][0]["event_id"], 2)


if __name__ == "__main__":
    unittest.main()

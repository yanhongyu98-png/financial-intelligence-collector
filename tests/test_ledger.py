import tempfile
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fincollect import ledger


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = ledger.connect(Path(self.temp.name) / "research.db")
        self.now = datetime.now(timezone.utc)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def pred(self, pid, due_days=-2):
        return dict(id=pid, prediction_family_id=pid, institution="TEST", domain="macro", prediction_type="direction", horizon_bucket="1m", published_at=(self.now-timedelta(days=30)).isoformat(), due_at=(self.now+timedelta(days=due_days)).isoformat(), claim="test", metric="test", baseline=100, success_rule="predefined", source_urls=["https://example.org/test"])

    def assessment(self, pid, outcome):
        return dict(id="a-"+pid, prediction_id=pid, assessed_at=self.now.isoformat(), outcome=outcome, actual=100, reason="test evidence", source_urls=["https://example.org/actual"])

    def test_denominator_excludes_pending_unscorable(self):
        ledger.ingest(self.db, {"predictions": [self.pred(p) for p in ("right", "wrong", "unknown")] + [self.pred("pending", 2)]})
        ledger.ingest(self.db, {"assessments": [self.assessment("right", "correct"), self.assessment("wrong", "incorrect"), self.assessment("unknown", "unscorable")]})
        stats = ledger.statistics(self.db)
        historical = next(s for s in stats if s["cohort"] == "historical_backfill")
        self.assertEqual(historical["accuracy"], .5)
        self.assertEqual(historical["resolved_sample_size"], 2)
        prospective = next(s for s in stats if s["cohort"] == "prospective")
        self.assertIsNone(prospective["accuracy"])

    def test_reject_overwrite_duplicate_family_premature_resolution(self):
        pred = self.pred("p", 2)
        ledger.ingest(self.db, {"predictions": [pred]})
        self.assertEqual(ledger.ingest(self.db, {"predictions": [pred]})["predictions"], 0)
        for batch in ({"predictions": [dict(pred, claim="revised")]}, {"predictions": [dict(pred, id="revision")]}, {"assessments": [self.assessment("p", "correct")]}):
            with self.assertRaises(ValueError):
                ledger.ingest(self.db, batch)

    def test_atomic_rollback(self):
        with self.assertRaises(ValueError):
            ledger.ingest(self.db, {"predictions": [self.pred("new")], "assessments": [self.assessment("missing", "correct")]})
        self.assertEqual(ledger.records(self.db, "predictions"), [])

    def test_cli_json_is_utf8_with_legacy_output_encoding(self):
        ledger.ingest(self.db, {"predictions": [dict(self.pred("unicode", 2), institution="中文测试") ]})
        result = subprocess.run(
            [sys.executable, "-m", "fincollect.ledger", "--db", str(Path(self.temp.name) / "research.db"), "stats"],
            env={**os.environ, "PYTHONIOENCODING": "ascii"}, capture_output=True, check=True,
        )
        stats = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual(stats[0]["institution"], "中文测试")

    def test_correction_retains_original(self):
        ledger.ingest(self.db, {"predictions": [self.pred("p")], "assessments": [self.assessment("p", "incorrect")]})
        revised = dict(self.assessment("p", "correct"), id="a-p-2", supersedes="a-p")
        ledger.ingest(self.db, {"assessments": [revised]})
        self.assertEqual(len(ledger.records(self.db, "assessments")), 2)
        self.assertEqual(ledger.statistics(self.db)[0]["accuracy"], 1)


if __name__ == "__main__":
    unittest.main()

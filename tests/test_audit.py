import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fincollect import ledger, store
from fincollect.audit import audit


SOURCE = {"id": "sample", "name": "Sample", "category": "test", "kind": "feed",
          "url": "https://example.org/feed"}


class RecordAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.collector_path = self.root / "collector.sqlite3"
        self.research_path = self.root / "research.sqlite3"
        store.connect(self.collector_path).close()
        db = ledger.connect(self.research_path)
        first = {"id": "one", "topic": "Research", "published_at": "2026-01-01T00:00:00+00:00",
                 "source_urls": ["https://example.org/one"], "summary": "Original", "speed_score": 2,
                 "scale_score": 3}
        revised = dict(first, id="one-trial-revision", summary="Revised", supersedes="one")
        prediction = {"id": "forecast-one", "prediction_family_id": "family-one", "institution": "Example",
                      "domain": "macro", "prediction_type": "numeric", "horizon_bucket": "1y",
                      "published_at": "2026-01-01T00:00:00+00:00", "due_at": "2027-01-01T00:00:00+00:00",
                      "claim": "Test", "metric": "Test metric", "baseline": "0", "success_rule": "Equals 1",
                      "source_urls": ["https://example.org/one"]}
        ledger.ingest(db, {"intelligence": [first, revised], "predictions": [prediction]})
        db.close()

    def test_counts_versions_and_pending_without_writing(self):
        before = self.research_path.stat().st_size
        result = audit(self.collector_path, self.research_path, [SOURCE], datetime.now(timezone.utc))
        self.assertEqual(result["collector"]["stored_source_items"], 0)
        self.assertEqual(result["collector"]["configured_sources"], 1)
        self.assertEqual(result["research"]["collections"]["intelligence"]["records"], 2)
        self.assertEqual(result["research"]["collections"]["intelligence"]["unsuperseded_versions"], 1)
        self.assertEqual(result["research"]["collections"]["intelligence"]["trial_named"], 1)
        self.assertEqual(result["research"]["prediction_verification"]["pending"], 1)
        self.assertEqual(result["research"]["market_records"]["asset_prices"], 0)
        self.assertEqual(self.research_path.stat().st_size, before)

    def test_missing_research_database_is_not_created(self):
        missing = self.root / "missing.sqlite3"
        with self.assertRaises(sqlite3.OperationalError):
            audit(self.collector_path, missing, [SOURCE])
        self.assertFalse(missing.exists())

    def test_legacy_ledger_reports_absent_market_tables_as_unknown(self):
        db = sqlite3.connect(self.research_path)
        for name in ledger.COLLECTIONS[6:]:
            db.execute(f"DROP TABLE {name}")
        db.commit()
        db.close()
        result = audit(self.collector_path, self.research_path, [SOURCE])
        self.assertIsNone(result["research"]["market_records"]["asset_prices"])

    def test_cli_uses_explicit_existing_research_path(self):
        config = self.root / "sources.json"
        config.write_text(json.dumps({"sources": [SOURCE]}), encoding="utf-8")
        result = subprocess.run([sys.executable, "-m", "fincollect", "--config", str(config),
                                 "--db", str(self.collector_path), "audit", "--research-db",
                                 str(self.research_path)], capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["research"]["prediction_verification"]["pending"], 1)

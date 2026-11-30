import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fincollect import store
from fincollect.collector import collect
from fincollect.http import Response, FetchError
from fincollect.maintenance import health, snapshot


SOURCE = {"id": "sample", "name": "Sample", "category": "test", "kind": "feed", "url": "https://example.org/feed"}
SECOND = dict(SOURCE, id="second")
FEED = b'<rss><channel><item><title>Research</title><link>https://example.org/research</link></item></channel></rss>'


class Client:
    def __init__(self, status=200):
        self.status = status

    def get(self, url, headers=None):
        if self.status == 503:
            raise FetchError("Unavailable")
        return Response(self.status, FEED, {}, url)


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.path = self.directory / "collector.sqlite3"
        self.db = store.connect(self.path)
        self.config = self.directory / "sources.json"
        self.config.write_text(json.dumps({"sources": [SOURCE, SECOND]}), encoding="utf-8")

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def cli(self, *args, database=None):
        return subprocess.run([sys.executable, "-m", "fincollect", "--db", str(database or self.path),
                               "--config", str(self.config), *args], capture_output=True, encoding="utf-8")

    def test_snapshot_restores_wal_and_event_history(self):
        self.db.execute("PRAGMA journal_mode=WAL")
        first = collect(self.db, [SOURCE], Client())
        backup = self.directory / "backup.sqlite3"
        snapshot(self.path, backup)
        target = self.directory / "restored.sqlite3"
        snapshot(backup, target)
        restored = store.connect(target)
        try:
            self.assertEqual(store.latest_run(restored), first)
            self.assertEqual(restored.execute("SELECT COUNT(*) FROM discovery_events").fetchone()[0], 1)
            repeat = collect(restored, [SOURCE], Client())
            self.assertEqual(repeat["counts"], {"baseline": 0, "new": 0, "updated": 0})
        finally:
            restored.close()

    def test_snapshot_does_not_overwrite_or_leave_temporary_files(self):
        collect(self.db, [SOURCE], Client())
        target = self.directory / "already-there.sqlite3"
        target.write_bytes(b"keep this file")
        with self.assertRaises(FileExistsError):
            snapshot(self.path, target)
        with self.assertRaises(ValueError):
            snapshot(self.path, self.path)
        self.assertEqual(target.read_bytes(), b"keep this file")
        with patch("fincollect.maintenance.os.link", side_effect=OSError("cannot publish")):
            with self.assertRaises(OSError):
                snapshot(self.path, self.directory / "unpublished.sqlite3")
        self.assertFalse(list(self.directory.glob(".snapshot-*")))
        self.assertFalse((self.directory / "unpublished.sqlite3").exists())

    def test_missing_and_corrupt_snapshot_rejected(self):
        missing = self.directory / "missing.sqlite3"
        corrupt = self.directory / "corrupt.sqlite3"
        corrupt.write_bytes(b"not SQLite")
        target = self.directory / "restore.sqlite3"
        for source in (missing, corrupt):
            with self.assertRaises(sqlite3.Error):
                snapshot(source, target)
            self.assertFalse(target.exists())
        self.assertFalse(missing.exists())

    def test_backup_supports_research_database_and_cli_restore_refuses_existing(self):
        research = self.directory / "research.sqlite3"
        with closing(sqlite3.connect(research)) as db:
            db.execute("CREATE TABLE predictions (id TEXT PRIMARY KEY)")
            db.execute("INSERT INTO predictions VALUES ('original')")
            db.commit()
        backup = self.directory / "research-backup.sqlite3"
        result = self.cli("backup", "--out", str(backup), database=research)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["integrity_check"], "ok")
        restored = self.directory / "research-restored.sqlite3"
        result = self.cli("restore", "--from", str(backup), database=restored)
        self.assertEqual(result.returncode, 0, result.stderr)
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(db.execute("SELECT id FROM predictions").fetchone()[0], "original")
        result = self.cli("restore", "--from", str(backup), database=restored)
        self.assertEqual(result.returncode, 1)
        self.assertIn("already exists", result.stderr)

    def test_health_preserves_failure_of_other_sources_after_subset_run(self):
        collect(self.db, [SOURCE, SECOND], Client(503))
        collect(self.db, [SOURCE], Client())
        result = health(self.db, [SOURCE, SECOND])
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["sources"][0]["issues"], [])
        self.assertIn("last_attempt_failed", result["sources"][1]["issues"])
        self.assertEqual(result["sources"][1]["last_status"], "error")
        self.assertEqual(result["event_cursor"], 1)

    def test_health_detects_overdue_checks_not_old_publications(self):
        collect(self.db, [SOURCE], Client())
        success = datetime.fromisoformat(store.state(self.db, SOURCE)["last_success"])
        self.assertEqual(health(self.db, [SOURCE], at=success + timedelta(hours=35))["status"], "healthy")
        result = health(self.db, [SOURCE], at=success + timedelta(hours=37))
        self.assertIn("check_overdue", result["sources"][0]["issues"])
        collect(self.db, [SOURCE], Client(304))
        self.assertEqual(health(self.db, [SOURCE])["sources"][0]["stored_items"], 1)

    def test_health_config_change_and_clock_skew(self):
        collect(self.db, [SOURCE], Client())
        changed = dict(SOURCE, include_url="/research")
        self.assertIn("baseline_required", health(self.db, [changed])["sources"][0]["issues"])
        past = datetime(2000, 1, 1, tzinfo=timezone.utc)
        self.assertIn("clock_skew", health(self.db, [SOURCE], at=past)["sources"][0]["issues"])

    def test_read_commands_do_not_create_missing_database(self):
        missing = self.directory / "typo.sqlite3"
        for command in (("status",), ("health",), ("events",), ("export", "--out", str(self.directory / "out")), ("collect", "--retry-failed")):
            result = self.cli(*command, database=missing)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(missing.exists())

    def test_read_commands_reject_foreign_database(self):
        foreign = self.directory / "foreign.sqlite3"
        with closing(sqlite3.connect(foreign)) as db:
            db.execute("CREATE TABLE unrelated (id TEXT)")
        result = self.cli("status", database=foreign)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Not a collector database", result.stderr)
        with closing(sqlite3.connect(foreign)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0], 1)

    def test_event_pagination_with_fixed_upper_cursor(self):
        collect(self.db, [SOURCE, SECOND], Client())
        result = self.cli("events", "--after", "0", "--until", "2", "--limit", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        page = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([event["event_id"] for event in page], [1])
        collect(self.db, [dict(SOURCE, id="third")], Client())
        result = self.cli("events", "--after", "1", "--until", "2", "--limit", "1")
        self.assertEqual([json.loads(line)["event_id"] for line in result.stdout.splitlines()], [2])
        result = self.cli("events")
        self.assertEqual(len(result.stdout.splitlines()), 3)
        for args in (("--after", "-1"), ("--after", "4", "--until", "3"), ("--limit", "0"), ("--after", str(2**63))):
            self.assertEqual(self.cli("events", *args).returncode, 1)

    def test_retry_noop_does_not_append_run_or_fetch(self):
        collect(self.db, [SOURCE, SECOND], Client())
        result = self.cli("collect", "--retry-failed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "nothing_to_retry")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM collection_runs").fetchone()[0], 1)

    def test_events_without_limit_keeps_unbounded_compatibility(self):
        with self.db:
            self.db.executemany("INSERT INTO discovery_events(run_id,payload) VALUES (?,?)", [("interrupted", "{}") for _ in range(1001)])
        result = self.cli("events")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1001)
        self.assertEqual(json.loads(result.stdout.splitlines()[-1])["event_id"], 1001)

    def test_retry_only_last_failed_sources_including_older_subset_failure(self):
        collect(self.db, [SOURCE, SECOND], Client(503))
        collect(self.db, [SOURCE], Client())
        # Run the real CLI in a subprocess with a deterministic HTTP client.
        # Any unexpected attempt to fetch the successful source fails this test.
        script = '''
import sys
from unittest.mock import patch
from fincollect.cli import main
from fincollect.http import Response
class Client:
    def __init__(self, *args, **kwargs): pass
    def get(self, url, headers=None):
        assert url == "https://example.org/second"
        return Response(200, b'<rss><channel><item><title>Research</title><link>https://example.org/research</link></item></channel></rss>', {}, url)
with patch("fincollect.cli.Client", Client):
    sys.exit(main())
'''
        second = dict(SECOND, url="https://example.org/second")
        self.config.write_text(json.dumps({"sources": [SOURCE, second]}), encoding="utf-8")
        result = subprocess.run([sys.executable, "-c", script, "--db", str(self.path), "--config", str(self.config),
                                 "collect", "--retry-failed", "--out", str(self.directory / "out")], capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([s["source_id"] for s in json.loads(result.stdout)["sources"]], ["second"])
        self.assertEqual(health(self.db, [SOURCE, second])["status"], "healthy")


if __name__ == "__main__":
    unittest.main()

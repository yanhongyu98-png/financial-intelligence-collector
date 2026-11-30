"""Offline diagnostics and verified, non-overwriting SQLite snapshots."""
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import store


SUCCESS = {"ok", "not_modified"}


def health(db, sources, stale_hours=36, at=None):
    if [row[0] for row in db.execute("PRAGMA quick_check")] != ["ok"]:
        raise ValueError("Collector database failed SQLite quick_check")
    at = at or datetime.now(timezone.utc)
    latest = store.latest_source_results(db, sources)
    results = []
    for source in sources:
        previous = latest.get(source["id"])
        state = store.state(db, source)
        last_success = state["last_success"] if state else None
        age = None
        issues = []
        if previous is None:
            issues.append("never_checked")
        elif previous["status"] not in SUCCESS:
            issues.append("last_attempt_failed")
        if not state:
            issues.append("baseline_required")
        if last_success:
            success_at = datetime.fromisoformat(last_success)
            if success_at.tzinfo is None:
                raise ValueError("Stored last_success must include a timezone")
            age = (at - success_at).total_seconds() / 3600
            if age < 0:
                issues.append("clock_skew")
            elif age > stale_hours:
                issues.append("check_overdue")
        else:
            issues.append("no_successful_check")
        count = db.execute("SELECT COUNT(*) FROM source_items WHERE source_id=?", (source["id"],)).fetchone()[0]
        results.append({
            "source_id": source["id"], "name": source["name"],
            "last_status": previous["status"] if previous else "not_run",
            "last_attempt_at": previous.get("checked_at") if previous else None,
            "last_success_at": last_success, "hours_since_success": round(age, 2) if age is not None else None,
            "stored_items": count, "issues": issues,
            "error": previous.get("error") if previous else None,
            "coverage_note": source.get("coverage_note", "Configured listing only"),
        })
    cursor = db.execute("SELECT COALESCE(MAX(event_id), 0) FROM discovery_events").fetchone()[0]
    return {"schema_version": 1, "checked_at": at.isoformat(), "database_check": "ok",
            "status": "degraded" if any(s["issues"] for s in results) else "healthy",
            "stale_after_hours": stale_hours, "event_cursor": cursor, "sources": results,
            "note": "Health concerns successful checks, not publication frequency or exhaustive historical coverage."}


def snapshot(source, destination):
    """Copy a committed SQLite snapshot, verify it, then publish without overwrite.

    Works for collector and research databases, including committed WAL data.
    A hard link publishes the verified temporary file atomically and fails if
    the destination exists. Unsupported filesystems return an explicit error.
    """
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if source == destination:
        raise ValueError("Source and destination must differ")
    if destination.exists():
        raise FileExistsError(f"Destination already exists: {destination}; choose a new path")
    # mode=ro prevents a typo or missing mount from becoming a new empty database.
    reader = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=30)
    temporary = None
    try:
        if reader.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("Source database failed SQLite quick_check")
        if not reader.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
            raise ValueError("Source database has no tables")
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".snapshot-", suffix=".sqlite3", dir=destination.parent)
        os.close(descriptor)
        writer = sqlite3.connect(temporary)
        try:
            reader.backup(writer)
            if writer.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Snapshot failed SQLite integrity_check")
        finally:
            writer.close()
        with open(temporary, "r+b") as saved:
            os.fsync(saved.fileno())
        os.link(temporary, destination)
    finally:
        reader.close()
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
    return {"status": "ok", "source": str(source), "destination": str(destination),
            "integrity_check": "ok", "bytes": destination.stat().st_size}

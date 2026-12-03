"""Read-only, compact accounting of collector and research state."""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import ledger, store
from .maintenance import health

RESEARCH_TABLES = set(ledger.COLLECTIONS[:6])
MARKET_TABLES = ledger.COLLECTIONS[6:]


def _research_db(path):
    path = Path(path).resolve()
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not RESEARCH_TABLES.issubset(tables):
            raise ValueError("Not a research ledger; required tables are missing")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Research ledger failed SQLite quick_check")
    except Exception:
        db.close()
        raise
    return db, tables


def _collection(db, name):
    rows = ledger.records(db, name)
    superseded = {row.get("supersedes") for row in rows if row.get("supersedes")}
    ids = {row["id"] for row in rows}
    trial_named = sum("trial" in row["id"].lower() or
                      "trial" in str(row.get("report_file", "")).lower() for row in rows)
    return {"records": len(rows), "unsuperseded_versions": sum(row["id"] not in superseded for row in rows),
            "trial_named": trial_named, "dangling_supersedes": sorted(superseded - ids)}


def audit(collector_path, research_path, sources, at=None):
    """Return observed storage state; never create, migrate or write either DB."""
    at = at or datetime.now(timezone.utc)
    collector_path, research_path = Path(collector_path).resolve(), Path(research_path).resolve()
    collector = store.open_existing(collector_path)
    try:
        from .brief_review import summary as brief_review_summary
        collector_health = health(collector, sources, at=at)
        latest = store.latest_run(collector)
        attention = [{"source_id": row["source_id"], "last_status": row["last_status"],
                      "issues": row["issues"]} for row in collector_health["sources"] if row["issues"]]
        collector_result = {
            "database": str(collector_path), "integrity": "ok",
            "runs": collector.execute("SELECT COUNT(*) FROM collection_runs").fetchone()[0],
            "stored_source_items": collector.execute("SELECT COUNT(*) FROM source_items").fetchone()[0],
            "item_versions": collector.execute("SELECT COUNT(*) FROM item_versions").fetchone()[0],
            "event_cursor": collector_health["event_cursor"],
            "brief_reviews": brief_review_summary(collector),
            "latest_run": {"finished_at": latest.get("finished_at"), "status": latest["status"],
                           "counts": latest["counts"]} if latest else None,
            "configured_sources": len(sources),
            "sources_needing_attention": attention,
        }
    finally:
        collector.close()

    research, tables = _research_db(research_path)
    try:
        collections = {name: _collection(research, name) for name in ledger.COLLECTIONS[:6]}
        runs = ledger.records(research, "runs")
        latest_run = runs[-1] if runs else None
        stats = ledger.statistics(research, at.isoformat())
        assessed = {row["prediction_id"] for row in ledger.records(research, "assessments")}
        due = [row["id"] for row in ledger.records(research, "predictions")
               if row["id"] not in assessed and ledger.timestamp(row["due_at"]) <= at]
        forecast = {key: sum(group[key] for group in stats)
                    for key in ("correct", "incorrect", "pending", "unscorable")}
        forecast["due_without_assessment"] = len(due)
        forecast["resolved_sample_size"] = forecast["correct"] + forecast["incorrect"]
        forecast["rankable_groups"] = sum(group["resolved_sample_size"] >= 30 for group in stats)
        forecast["groups"] = stats
        research_result = {
            "database": str(research_path), "integrity": "ok", "collections": collections,
            "market_records": {name: research.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                               if name in tables else None for name in MARKET_TABLES},
            "latest_run": {"cutoff_at": latest_run["cutoff_at"], "status": latest_run["status"],
                           "report_file": latest_run["report_file"],
                           "report_exists": Path(latest_run["report_file"]).is_file()} if latest_run else None,
            "prediction_verification": forecast,
        }
    finally:
        research.close()
    return {"checked_at": at.isoformat(), "collector": collector_result, "research": research_result,
            "notes": ["This audits only the two explicitly named local databases; other AI environments are not synchronized.",
                      "Collector discoveries are not automatically reviewed research records.",
                      "Trial-named counts are filename/ID hints, not a determination that evidence is invalid.",
                      "Missing market tables are null, not zero; no prices or forecasts are inferred."]}

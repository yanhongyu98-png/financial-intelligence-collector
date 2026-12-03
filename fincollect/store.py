"""Transactional discovery state; source-specific versions preserve provenance."""
import json
import sqlite3
from pathlib import Path

from .parsers import digest


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS source_state (
            source_id TEXT PRIMARY KEY, config_hash TEXT NOT NULL, initialized INTEGER NOT NULL,
            etag TEXT, last_modified TEXT, last_success TEXT);
        CREATE TABLE IF NOT EXISTS source_items (
            source_id TEXT NOT NULL, item_id TEXT NOT NULL, first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL, current_hash TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(source_id, item_id));
        CREATE TABLE IF NOT EXISTS item_versions (
            source_id TEXT NOT NULL, item_id TEXT NOT NULL, version_hash TEXT NOT NULL,
            observed_at TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(source_id, item_id, version_hash));
        CREATE TABLE IF NOT EXISTS collection_runs (
            run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS discovery_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS brief_reviews (
            review_id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id INTEGER NOT NULL REFERENCES discovery_events(event_id),
            reviewed_at TEXT NOT NULL, reviewer TEXT NOT NULL,
            decision TEXT NOT NULL CHECK(decision IN ('approved','rejected')),
            reason TEXT NOT NULL, original_url TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_brief_reviews_event ON brief_reviews(event_id, review_id);
    """)
    return db


def open_existing(path):
    """Inspection must never create a fresh database or migrate a foreign file."""
    path = Path(path).resolve()
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {"source_state", "source_items", "item_versions", "collection_runs", "discovery_events"}
        if not required.issubset(tables):
            raise ValueError("Not a collector database; required tables are missing")
    except Exception:
        db.close()
        raise
    return db


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def fingerprint(source):
    return digest(encode(source))


def state(db, source):
    row = db.execute("SELECT * FROM source_state WHERE source_id=?", (source["id"],)).fetchone()
    return dict(row) if row and row["config_hash"] == fingerprint(source) else None


def known(db, source_id, item_id):
    return db.execute("SELECT 1 FROM source_items WHERE source_id=? AND item_id=?", (source_id, item_id)).fetchone() is not None


def save_items(db, source, items, headers, observed_at, run_id):
    previous_state = state(db, source)
    baseline = previous_state is None or not previous_state["initialized"]
    changes = []
    with db:
        for item in items:
            payload = encode(item)
            hashed = digest(payload)
            row = db.execute("SELECT * FROM source_items WHERE source_id=? AND item_id=?", (source["id"], item["id"])).fetchone()
            if row is None or row["current_hash"] != hashed:
                change = "baseline" if baseline else ("new" if row is None else "updated")
                changes.append({**item, "source_id": source["id"], "source_name": source["name"],
                                "category": source["category"], "listing_url": source["url"],
                                "change": change, "observed_at": observed_at,
                                "first_seen_at": row["first_seen"] if row else observed_at,
                                "version_hash": hashed})
                cursor = db.execute("INSERT INTO discovery_events(run_id,payload) VALUES (?,?)", (run_id, encode(changes[-1])))
                changes[-1]["event_id"] = cursor.lastrowid
                db.execute("INSERT OR IGNORE INTO item_versions VALUES (?,?,?,?,?)", (source["id"], item["id"], hashed, observed_at, payload))
            db.execute("""INSERT INTO source_items VALUES (?,?,?,?,?,?)
                ON CONFLICT(source_id,item_id) DO UPDATE SET
                last_seen=excluded.last_seen,current_hash=excluded.current_hash,payload=excluded.payload""",
                       (source["id"], item["id"], observed_at, observed_at, hashed, payload))
        db.execute("""INSERT INTO source_state VALUES (?,?,?,?,?,?)
            ON CONFLICT(source_id) DO UPDATE SET config_hash=excluded.config_hash,
            initialized=excluded.initialized,etag=excluded.etag,last_modified=excluded.last_modified,last_success=excluded.last_success""",
                   (source["id"], fingerprint(source), 1, headers.get("etag"), headers.get("last-modified"), observed_at))
    return changes, baseline


def touch(db, source_id, observed_at):
    with db:
        db.execute("UPDATE source_state SET last_success=? WHERE source_id=?", (observed_at, source_id))


def save_run(db, report):
    with db:
        db.execute("INSERT INTO collection_runs VALUES (?,?,?,?)", (report["run_id"], report["started_at"], report["finished_at"], encode(report)))


def latest_run(db):
    row = db.execute("SELECT payload FROM collection_runs ORDER BY rowid DESC LIMIT 1").fetchone()
    return json.loads(row["payload"]) if row else None


def latest_source_results(db, sources):
    """A subset retry must not hide other publishers' earlier failures."""
    remaining = {source["id"] for source in sources}
    results = {}
    if not remaining:
        return results
    for row in db.execute("SELECT payload FROM collection_runs ORDER BY rowid DESC"):
        for result in json.loads(row["payload"])["sources"]:
            source_id = result["source_id"]
            if source_id in remaining:
                results[source_id] = result
                remaining.remove(source_id)
        if not remaining:
            break
    return results

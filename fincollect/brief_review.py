"""Append-only original-page review of high-attention collector candidates."""
import json
from datetime import datetime, timezone


def _latest_reviews(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "brief_reviews" not in tables:
        return {}
    latest = {}
    for row in db.execute("SELECT * FROM brief_reviews ORDER BY review_id"):
        latest[row["event_id"]] = dict(row)
    return latest


def summary(db):
    """Read-only count of review versions and latest decisions; null for legacy DBs."""
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "brief_reviews" not in tables:
        return None
    latest = _latest_reviews(db)
    return {"records": db.execute("SELECT COUNT(*) FROM brief_reviews").fetchone()[0],
            "reviewed_events": len(latest),
            "approved_current": sum(r["decision"] == "approved" for r in latest.values()),
            "rejected_current": sum(r["decision"] == "rejected" for r in latest.values())}


def queue(db, *, after=0, until=None, limit=100, status="pending"):
    """Page reviewed or pending new/updated high-attention events by event ID."""
    if not 0 <= after <= 2**63 - 1 or not 1 <= limit <= 1000:
        raise ValueError("Invalid cursor or page limit")
    upper = until if until is not None else db.execute("SELECT COALESCE(MAX(event_id),0) FROM discovery_events").fetchone()[0]
    if not after <= upper <= 2**63 - 1 or status not in ("pending", "approved", "rejected", "all"):
        raise ValueError("Invalid upper cursor or review status")
    reviews = _latest_reviews(db)
    selected, cursor = [], after
    for row in db.execute("SELECT event_id, payload FROM discovery_events WHERE event_id>? AND event_id<=? ORDER BY event_id",
                          (after, upper)):
        cursor = row["event_id"]
        item = json.loads(row["payload"])
        if not item.get("brief_candidate") or item.get("change") not in ("new", "updated"):
            continue
        review = reviews.get(cursor)
        state = review["decision"] if review else "pending"
        if status != "all" and state != status:
            continue
        selected.append({"event_id": cursor, "title": item.get("title"), "url": item.get("url"),
                         "published_at": item.get("published_at"), "source_id": item.get("source_id"),
                         "change": item.get("change"), "priority": item.get("brief_priority"),
                         "selection_reasons": item.get("brief_selection_reasons", []),
                         "review_status": state, "review": review})
        if len(selected) >= limit:
            break
    return {"items": selected, "next_after": cursor, "upper_cursor": upper,
            "has_more": cursor < upper, "status_filter": status,
            "note": "Title selection is a cue; approval concerns brief inclusion, not verification of a price forecast."}


def record(db, *, event_id, decision, reason, original_url, reviewer):
    if not isinstance(event_id, int) or event_id <= 0 or decision not in ("approved", "rejected"):
        raise ValueError("Invalid event ID or review decision")
    if not all(isinstance(value, str) and value.strip() and len(value) <= 1000
               for value in (reason, original_url, reviewer)):
        raise ValueError("Review needs a reason, original URL and reviewer")
    row = db.execute("SELECT payload FROM discovery_events WHERE event_id=?", (event_id,)).fetchone()
    if row is None:
        raise ValueError("Review event does not exist")
    item = json.loads(row["payload"])
    if not item.get("brief_candidate") or item.get("change") not in ("new", "updated"):
        raise ValueError("Only new/updated high-attention candidates can be reviewed")
    if original_url != item.get("url"):
        raise ValueError("Original URL must match the collector event")
    latest = _latest_reviews(db).get(event_id)
    if latest and all(latest[key] == value for key, value in
                      (("decision", decision), ("reason", reason.strip()),
                       ("original_url", original_url), ("reviewer", reviewer.strip()))):
        return {"review_id": latest["review_id"], "event_id": event_id, "status": "already_recorded"}
    reviewed_at = datetime.now(timezone.utc).isoformat()
    with db:
        cursor = db.execute("""INSERT INTO brief_reviews(event_id,reviewed_at,reviewer,decision,reason,original_url)
                            VALUES (?,?,?,?,?,?)""",
                            (event_id, reviewed_at, reviewer.strip(), decision, reason.strip(), original_url))
    return {"review_id": cursor.lastrowid, "event_id": event_id, "status": "recorded",
            "decision": decision, "reviewed_at": reviewed_at}

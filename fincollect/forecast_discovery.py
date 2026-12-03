"""Conservative, auditable forecast candidates from official public pages."""
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import collector, market, parsers, store
from .http import Client

INDEX = re.compile(r"\bS\s*&\s*P\s*500\b", re.I)
TARGET = re.compile(r"\b(?:target|forecast|project|reach)\b", re.I)
NUMBER = re.compile(r"\b(?:\d{1,2},\d{3}|\d{4,5})(?:\.\d+)?\b")
SOURCE_CATEGORIES = {"public_figure", "investment_bank", "asset_manager"}


def extract_sp500_targets(text):
    """Find explicit target wording; leave horizon and speaker for review."""
    results, seen = [], set()
    for match in INDEX.finditer(text):
        after = text[match.end():match.end() + 170]
        target = TARGET.search(after)
        if not target or target.start() > 95:
            continue
        phrase = after[target.end():target.end() + 75]
        for number in NUMBER.finditer(phrase):
            value = float(number.group().replace(",", ""))
            if not 3000 <= value <= 30000:
                continue
            excerpt = text[max(0, match.start() - 100):match.end() + target.end() + number.end() + 40].strip()
            excerpt = re.sub(r"\s+", " ", excerpt)[:500]
            key = (value, excerpt)
            if key not in seen:
                seen.add(key)
                results.append({"asset": "sp500", "proposed_target_price": value,
                                "evidence_excerpt": excerpt})
            break
    return results


def candidates_from_html(body, event, detected_at):
    metadata = parsers.article_metadata(body)
    text = parsers.plain(body.decode("utf-8", "replace"), 500_000)
    result = []
    for match in extract_sp500_targets(text):
        signature = json.dumps([event["url"], match["asset"], match["proposed_target_price"],
                                match["evidence_excerpt"]], ensure_ascii=False, separators=(",", ":"))
        result.append({"id": "forecast-candidate-" + hashlib.sha256(signature.encode()).hexdigest()[:24],
                       "asset": match["asset"], "proposed_target_price": match["proposed_target_price"],
                       "evidence_excerpt": match["evidence_excerpt"], "source_urls": [event["url"]],
                       "source_event_id": event["event_id"], "source_id": event["source_id"],
                       "source_title": metadata["title"] or event.get("title", ""),
                       "published_at": metadata["published_at"] or event.get("published_at"),
                       "detected_at": detected_at, "review_status": "pending_original_review",
                       "review_note": "Speaker, target horizon, price-vs-return basis, scenario and publication date must be confirmed before formal entry."})
    return result


def validate_record(db, name, item):
    from .ledger import records, timestamp
    if not isinstance(item.get("id"), str) or not item["id"]:
        raise ValueError("Candidate record needs an id")
    market.source_urls(item)
    now = datetime.now(timezone.utc)
    if name == "forecast_candidates":
        required = ("asset", "proposed_target_price", "evidence_excerpt", "source_event_id",
                    "source_id", "source_title", "detected_at", "review_status")
        if any(item.get(field) in (None, "") for field in required):
            raise ValueError("Forecast candidate lacks evidence fields")
        if item["asset"] not in market.registry():
            raise ValueError("Unknown candidate asset")
        market.number(item["proposed_target_price"], "candidate target")
        if not isinstance(item["source_event_id"], int) or item["source_event_id"] <= 0:
            raise ValueError("Candidate needs a positive collector event ID")
        if len(item["evidence_excerpt"]) < 20 or item["review_status"] != "pending_original_review":
            raise ValueError("Candidate must retain a substantial excerpt and pending review")
        if timestamp(item["detected_at"]) > now:
            raise ValueError("Candidate detection time cannot be in the future")
    elif name == "forecast_candidate_reviews":
        if item.get("decision") not in ("accepted", "rejected", "needs_more_evidence"):
            raise ValueError("Invalid candidate review decision")
        if not item.get("reason") or not item.get("candidate_id") or not item.get("reviewed_at"):
            raise ValueError("Candidate review needs id, time and reason")
        if timestamp(item["reviewed_at"]) > now:
            raise ValueError("Candidate review time cannot be in the future")
        candidate = next((c for c in records(db, "forecast_candidates") if c["id"] == item["candidate_id"]), None)
        if candidate is None:
            raise ValueError("Candidate review has no candidate")
        earlier = [r for r in records(db, name) if r["candidate_id"] == item["candidate_id"]]
        if earlier and item.get("supersedes") != earlier[-1]["id"]:
            raise ValueError("Candidate review correction must supersede the latest review")
        if earlier and timestamp(item["reviewed_at"]) < timestamp(earlier[-1]["reviewed_at"]):
            raise ValueError("Candidate review correction cannot predate its predecessor")
        if not earlier and item.get("supersedes"):
            raise ValueError("Candidate review correction has no predecessor")
        if item["decision"] == "accepted":
            forecast = next((f for f in records(db, "asset_forecasts") if f["id"] == item.get("forecast_id")), None)
            if (not forecast or forecast["asset"] != candidate["asset"] or
                    forecast["target_price"] != candidate["proposed_target_price"] or
                    not set(candidate["source_urls"]).intersection(forecast["source_urls"])):
                raise ValueError("Accepted candidate needs a matching sourced formal forecast")
    else:
        raise ValueError("Unknown candidate collection")


def candidate_queue(db):
    from .ledger import records
    reviews = {r["candidate_id"]: r for r in records(db, "forecast_candidate_reviews")}
    return [{**c, "current_review": reviews.get(c["id"])} for c in records(db, "forecast_candidates")]


def scan_events(db, collector_db, *, after, until=None, limit=100, fake_ip_cidrs=(), client=None):
    """Read a bounded event page; on any fetch error keep the old cursor."""
    from .ledger import ingest, utcnow
    if after < 0 or until is not None and until < after or not 1 <= limit <= 500:
        raise ValueError("Invalid event cursor or page limit")
    source_by_id = {s["id"]: s for s in collector.load_config("config/sources.json")}
    origin = store.open_existing(Path(collector_db))
    try:
        rows = origin.execute("SELECT event_id,payload FROM discovery_events WHERE event_id>? AND (? IS NULL OR event_id<=?) ORDER BY event_id LIMIT ?",
                              (after, until, until, limit)).fetchall()
    finally:
        origin.close()
    client = client or Client(fake_ip_cidrs=fake_ip_cidrs)
    added = 0
    fetched = 0
    failures = []
    skipped = {"baseline": 0, "out_of_scope": 0}
    last = after
    for raw in rows:
        event = json.loads(raw["payload"])
        event["event_id"] = raw["event_id"]
        if event.get("change") == "baseline":
            skipped["baseline"] += 1
            last = raw["event_id"]
            continue
        source = source_by_id.get(event.get("source_id"))
        if source is None:
            failures.append({"event_id": raw["event_id"], "url": event.get("url"),
                             "error": "Source is absent from current trusted configuration"})
            last = raw["event_id"]
            continue
        if source["category"] not in SOURCE_CATEGORIES or event.get("content_type") != "web" or \
                urlsplit(event.get("url", "")).scheme != "https" or \
                not parsers.allowed(event["url"], source):
            skipped["out_of_scope"] += 1
            last = raw["event_id"]
            continue
        if fetched >= 20:
            break
        fetched += 1
        try:
            candidates = candidates_from_html(client.get(event["url"]).body, event, utcnow())
            added += ingest(db, {"forecast_candidates": candidates})["forecast_candidates"]
        except Exception as error:
            failures.append({"event_id": raw["event_id"], "url": event["url"],
                             "error": f"{type(error).__name__}: {error}"})
        last = raw["event_id"]
    return {"events_seen": len(rows), "pages_fetched": fetched, "candidates_added": added,
            "skipped": skipped,
            "failures": failures, "last_examined_event_id": last,
            "next_after": after if failures else last,
            "status": "partial" if failures else "complete",
            "note": "Candidates are unverified. A failed page keeps next_after unchanged; reruns are idempotent. Baseline events are skipped."}

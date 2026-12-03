"""Fetch bounded, attributed public gold and central-bank FX references."""
import json
import math
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from .http import Client
from . import market

GOLD_URL = "https://api.gold-api.com/price/XAU"
ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"


def gold_snapshot(body, observed_at):
    data = json.loads(body)
    if data.get("symbol") != "XAU" or data.get("currency") != "USD":
        raise ValueError("Gold endpoint returned a different metal or currency")
    price = market.number(data.get("price"), "gold price")
    updated = datetime.fromisoformat(data["updatedAt"].replace("Z", "+00:00"))
    if updated.tzinfo is None:
        raise ValueError("Gold update time needs a timezone")
    updated = updated.astimezone(timezone.utc)
    if not observed_at - timedelta(hours=36) <= updated <= observed_at + timedelta(minutes=5):
        raise ValueError("Gold spot update is stale or in the future")
    return {"asset": "xauusd", "trade_date": updated.date().isoformat(), "close": price,
            "source_asof": updated.isoformat(), "price_kind": "intraday_spot_snapshot",
            "source_urls": [GOLD_URL]}


def ecb_usdcny(body, observed_at):
    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise ValueError("ECB XML contains a DTD or entity declaration")
    root = ET.fromstring(body)
    cubes = [node for node in root.iter() if node.tag.rsplit("}", 1)[-1] == "Cube"]
    dates = [node for node in cubes if "time" in node.attrib]
    if len(dates) != 1:
        raise ValueError("ECB response needs one dated observation")
    trade_date = market.day(dates[0].attrib["time"])
    if trade_date > observed_at.date() or (observed_at.date() - trade_date).days > 5:
        raise ValueError("ECB rate is stale or dated in the future")
    rates = {node.attrib["currency"]: market.number(float(node.attrib["rate"]), "ECB rate")
             for node in dates[0] if "currency" in node.attrib and "rate" in node.attrib}
    if "USD" not in rates or "CNY" not in rates:
        raise ValueError("ECB response lacks USD or CNY")
    cross = rates["CNY"] / rates["USD"]
    if not math.isfinite(cross) or cross <= 0:
        raise ValueError("Invalid ECB USD/CNY cross rate")
    return {"asset": "usdcny", "trade_date": trade_date.isoformat(), "close": cross,
            "source_asof": trade_date.isoformat(), "price_kind": "ecb_eur_cross_reference",
            "source_urls": [ECB_URL]}


def fetch_reference_prices(db, *, client=None, observed_at=None):
    """Store one value per source day; changed same-day values need explicit review."""
    from .ledger import ingest, records

    client = client or Client()
    observed_at = observed_at or datetime.now(timezone.utc)
    if observed_at.tzinfo is None:
        raise ValueError("Observation time needs a timezone")
    observed_at = observed_at.astimezone(timezone.utc)
    existing = market.latest_by_key(db, "asset_prices", lambda r: (r["asset"], r["trade_date"]))
    results = []
    for asset, url, parse in (("xauusd", GOLD_URL, gold_snapshot), ("usdcny", ECB_URL, ecb_usdcny)):
        try:
            row = parse(client.get(url).body, observed_at)
            key = (asset, row["trade_date"])
            prior = existing.get(key)
            if prior:
                # A live spot tick naturally changes during the day; the first
                # snapshot is the deliberate daily reference, not a conflict.
                status = ("already_recorded" if asset == "xauusd" or abs(prior["close"] - row["close"]) < 1e-9
                          else "same_day_change_needs_review")
                results.append({"asset": asset, "source_url": url, "status": status,
                                "source_date": row["trade_date"], "stored_price_id": prior["id"]})
                continue
            spec = market.registry()[asset]
            row.update(id=f"auto-{asset}-{row['trade_date']}", observed_at=observed_at.isoformat(),
                       currency=spec["currency"], unit=spec["unit"], quote_type=spec["quote_type"])
            ingest(db, {"asset_prices": [row]})
            existing[key] = row
            results.append({"asset": asset, "source_url": url, "status": "recorded",
                            "source_date": row["trade_date"], "price_id": row["id"], "close": row["close"]})
        except Exception as error:
            results.append({"asset": asset, "source_url": url, "status": "failed",
                            "error": f"{type(error).__name__}: {error}"})
    derived = market.derive_gold(db)
    healthy = sum(r["status"] in ("recorded", "already_recorded") for r in results)
    status = "complete" if healthy == len(results) else "partial" if healthy else "failed"
    uncovered = [a["id"] for a in market.load_assets() if a["id"] not in ("xauusd", "usdcny", "xaucnyg")]
    return {"status": "partial" if status != "failed" else "failed", "configured_sources_status": status,
            "sources": results, "uncovered_assets": uncovered, "derived_gold_records": derived["asset_prices"],
            "note": "Gold is a dated spot snapshot, ECB USD/CNY is a EUR cross reference; neither is a synchronized market close. Stock and index prices still need a separate approved source."}

"""Fetch bounded, attributed public gold and central-bank FX references."""
import json
import math
import os
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from .http import Client
from . import market

GOLD_URL = "https://api.gold-api.com/price/XAU"
ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
FRED_URL = "https://api.stlouisfed.org/fred/series/observations"
ALPHA_URL = "https://www.alphavantage.co/query"
INDEX_SERIES = {"sp500": "SP500", "nasdaq_composite": "NASDAQCOM"}
EQUITY_SYMBOLS = {"nvda": "NVDA", "msft": "MSFT", "googl": "GOOGL", "amzn": "AMZN",
                  "meta": "META", "aapl": "AAPL", "avgo": "AVGO", "amd": "AMD",
                  "tsm": "TSM", "asml": "ASML"}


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


def _recent_close_date(value, observed_at):
    trade_date = market.day(value)
    if trade_date > observed_at.date() or (observed_at.date() - trade_date).days > 5:
        raise ValueError("Latest close is stale or dated in the future")
    return trade_date.isoformat()


def fred_close(body, observed_at, asset):
    """FRED's dated closing index observation, never a current-day proxy."""
    data = json.loads(body)
    observations = data.get("observations")
    if not isinstance(observations, list):
        raise ValueError("FRED returned no observations")
    for item in sorted(observations, key=lambda item: item.get("date", ""), reverse=True):
        if item.get("value") in (None, "."):
            continue
        trade_date = _recent_close_date(item["date"], observed_at)
        close = market.number(float(item["value"]), "FRED close")
        series = INDEX_SERIES[asset]
        return {"asset": asset, "trade_date": trade_date, "close": close,
                "source_asof": trade_date, "price_kind": "daily_index_close",
                "source_urls": [f"https://fred.stlouisfed.org/series/{series}"]}
    raise ValueError("FRED has no numeric close")


def alpha_close(body, observed_at, asset):
    """Alpha Vantage daily raw (unadjusted) stock/ADR close."""
    data = json.loads(body)
    symbol = EQUITY_SYMBOLS[asset]
    meta = data.get("Meta Data") or {}
    series = data.get("Time Series (Daily)")
    if meta.get("2. Symbol", "").upper() != symbol or not isinstance(series, dict) or not series:
        # API limit and entitlement responses deliberately do not enter the ledger.
        raise ValueError("Alpha Vantage returned no daily series for requested symbol")
    trade_date = _recent_close_date(max(series), observed_at)
    close = market.number(float(series[trade_date]["4. close"]), "Alpha Vantage close")
    public_url = ALPHA_URL + "?" + urlencode({"function": "TIME_SERIES_DAILY", "symbol": symbol})
    return {"asset": asset, "trade_date": trade_date, "close": close,
            "source_asof": trade_date, "price_kind": "daily_unadjusted_close",
            "source_urls": [public_url]}


def fetch_reference_prices(db, *, client=None, observed_at=None, fred_key=None, alpha_key=None):
    """Store one value per source day; changed same-day values need explicit review."""
    from .ledger import ingest

    client = client or Client()
    observed_at = observed_at or datetime.now(timezone.utc)
    if observed_at.tzinfo is None:
        raise ValueError("Observation time needs a timezone")
    observed_at = observed_at.astimezone(timezone.utc)
    existing = market.latest_by_key(db, "asset_prices", lambda r: (r["asset"], r["trade_date"]))
    results = []
    sources = [("xauusd", GOLD_URL, gold_snapshot, GOLD_URL, False),
               ("usdcny", ECB_URL, ecb_usdcny, ECB_URL, False)]
    fred_key = fred_key if fred_key is not None else os.environ.get("FRED_API_KEY", "")
    alpha_key = alpha_key if alpha_key is not None else os.environ.get("ALPHAVANTAGE_API_KEY", "")
    for asset, series in INDEX_SERIES.items():
        source = f"https://fred.stlouisfed.org/series/{series}"
        url = FRED_URL + "?" + urlencode({"series_id": series, "api_key": fred_key,
                                         "file_type": "json", "sort_order": "desc", "limit": 10}) if fred_key else None
        sources.append((asset, url, lambda body, when, a=asset: fred_close(body, when, a), source, True))
    for asset, symbol in EQUITY_SYMBOLS.items():
        public_url = ALPHA_URL + "?" + urlencode({"function": "TIME_SERIES_DAILY", "symbol": symbol})
        url = public_url + "&" + urlencode({"outputsize": "compact", "apikey": alpha_key}) if alpha_key else None
        sources.append((asset, url, lambda body, when, a=asset: alpha_close(body, when, a), public_url, True))
    for asset, url, parse, public_url, keyed in sources:
        if url is None:
            results.append({"asset": asset, "source_url": public_url, "status": "skipped_missing_key",
                            "required_env": "FRED_API_KEY" if asset in INDEX_SERIES else "ALPHAVANTAGE_API_KEY"})
            continue
        try:
            row = parse(client.get(url).body, observed_at)
            key = (asset, row["trade_date"])
            prior = existing.get(key)
            if prior:
                # A live spot tick naturally changes during the day; the first
                # snapshot is the deliberate daily reference, not a conflict.
                status = ("already_recorded" if asset == "xauusd" or abs(prior["close"] - row["close"]) < 1e-9
                          else "same_day_change_needs_review")
                results.append({"asset": asset, "source_url": public_url, "status": status,
                                "source_date": row["trade_date"], "stored_price_id": prior["id"]})
                continue
            spec = market.registry()[asset]
            row.update(id=f"auto-{asset}-{row['trade_date']}", observed_at=observed_at.isoformat(),
                       currency=spec["currency"], unit=spec["unit"], quote_type=spec["quote_type"])
            ingest(db, {"asset_prices": [row]})
            existing[key] = row
            results.append({"asset": asset, "source_url": public_url, "status": "recorded",
                            "source_date": row["trade_date"], "price_id": row["id"], "close": row["close"]})
        except Exception as error:
            # Provider keys travel in the API query. Never echo them through a
            # transport exception, report, source URL or database field.
            results.append({"asset": asset, "source_url": public_url, "status": "failed",
                            "error": type(error).__name__ if keyed else f"{type(error).__name__}: {error}"})
    derived = market.derive_gold(db)
    healthy_assets = {r["asset"] for r in results if r["status"] in ("recorded", "already_recorded")}
    # Derived coverage is reported only for a same-date pair seen this run.
    gold_dates = {r["source_date"] for r in results if r["asset"] == "xauusd" and r.get("source_date")}
    fx_dates = {r["source_date"] for r in results if r["asset"] == "usdcny" and r.get("source_date")}
    if gold_dates & fx_dates:
        healthy_assets.add("xaucnyg")
    uncovered = [a["id"] for a in market.load_assets() if a["id"] not in healthy_assets]
    healthy = len(healthy_assets)
    status = "complete" if not uncovered else "partial" if healthy else "failed"
    attempted = [r for r in results if r["status"] != "skipped_missing_key"]
    configured_status = ("complete" if all(r["status"] in ("recorded", "already_recorded") for r in attempted)
                         else "partial" if any(r["status"] in ("recorded", "already_recorded") for r in attempted)
                         else "failed")
    return {"status": status, "configured_sources_status": configured_status,
            "sources": results, "uncovered_assets": uncovered, "derived_gold_records": derived["asset_prices"],
            "note": "Gold is a dated intraday snapshot, ECB USD/CNY is a EUR cross reference; stocks and indices are dated daily closes. Check each source_date; this is not a synchronized market close."}

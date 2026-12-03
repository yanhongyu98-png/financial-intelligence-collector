"""Auditable asset closes, target-price forecasts and out-of-sample reviews."""
import hashlib
import csv
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ASSETS_CONFIG = Path("config/assets.json")
TROY_OUNCE_GRAMS = 31.1034768


def load_assets():
    data = json.loads(ASSETS_CONFIG.read_text(encoding="utf-8-sig"))
    if data.get("schema_version") != 1 or not isinstance(data.get("assets"), list):
        raise ValueError("Unsupported asset registry")
    ids = set()
    for asset in data["assets"]:
        if (not re.fullmatch(r"[a-z0-9_]+", asset.get("id", "")) or asset["id"] in ids or
                any(not isinstance(asset.get(key), str) or not asset[key]
                    for key in ("name", "symbol", "currency", "unit", "quote_type", "market"))):
            raise ValueError("Invalid or duplicate asset definition")
        ids.add(asset["id"])
    return data["assets"]


def registry():
    return {asset["id"]: asset for asset in load_assets()}


def day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Expected a YYYY-MM-DD date")
    return date.fromisoformat(value)


def number(value, field):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{field} must be a finite positive number")
    return float(value)


def source_urls(item):
    urls = item.get("source_urls")
    if not isinstance(urls, list) or not urls or not all(isinstance(u, str) and u.startswith("https://") for u in urls):
        raise ValueError("Original HTTPS source_urls are required")


def latest_by_key(db, collection, key):
    from .ledger import records
    latest = {}
    for row in records(db, collection):
        latest[key(row)] = row
    return latest


def active_forecasts(db, as_of=None):
    from .ledger import records, timestamp
    cutoff = timestamp(as_of) if as_of else None
    latest = {}
    for row in records(db, "asset_forecasts"):
        if cutoff is not None and timestamp(row["recorded_at"]) > cutoff:
            continue
        key = (row["forecaster_id"], row["family_id"], row["scenario_kind"], row.get("scenario_label"))
        latest[key] = row
    return list(latest.values())


def validate_record(db, name, item):
    from .ledger import records, timestamp
    if not isinstance(item.get("id"), str) or not item["id"]:
        raise ValueError("Every market record requires an id")
    source_urls(item)
    assets = registry()
    if name == "asset_prices":
        asset = assets.get(item.get("asset"))
        if asset is None:
            raise ValueError("Unknown tracked asset")
        trade_date = day(item.get("trade_date"))
        if trade_date > datetime.now(timezone.utc).date():
            raise ValueError("Cannot import a future close")
        number(item.get("close"), "close")
        if any(item.get(k) != asset[k] for k in ("currency", "unit", "quote_type")):
            raise ValueError("Quote currency, unit or type differs from asset registry")
        if timestamp(item.get("observed_at", "")) > datetime.now(timezone.utc):
            raise ValueError("Observed time cannot be in the future")
        previous = latest_by_key(db, name, lambda r: (r["asset"], r["trade_date"])).get((item["asset"], item["trade_date"]))
        if previous and item.get("supersedes") != previous["id"]:
            raise ValueError("Price correction must supersede the latest same-day close")
        if not previous and item.get("supersedes"):
            raise ValueError("Price correction has no prior close")
        if item["asset"] == "xaucnyg":
            ids = item.get("derived_from")
            if not isinstance(ids, list) or len(ids) != 2:
                raise ValueError("Derived gold requires both source price IDs")
            original = {r["id"]: r for r in records(db, name) if r["id"] in ids}
            if set(original) != set(ids) or {r["asset"] for r in original.values()} != {"xauusd", "usdcny"}:
                raise ValueError("Derived gold inputs are absent or of wrong type")
            if any(r["trade_date"] != item["trade_date"] for r in original.values()):
                raise ValueError("Derived gold inputs must share a reference date")
            inputs = {r["asset"]: r["close"] for r in original.values()}
            expected = inputs["xauusd"] * inputs["usdcny"] / TROY_OUNCE_GRAMS
            if abs(expected - item["close"]) > max(1e-6, expected * 1e-8):
                raise ValueError("Gold conversion does not match source prices")
    elif name == "asset_forecasts":
        asset = assets.get(item.get("asset"))
        if asset is None:
            raise ValueError("Unknown tracked asset")
        if any(not isinstance(item.get(k), str) or not item[k] for k in ("family_id", "forecaster_id", "forecaster_name", "institution", "claim")):
            raise ValueError("Forecast needs a named forecaster, institution, family and claim")
        published = timestamp(item.get("published_at", ""))
        if published > datetime.now(timezone.utc):
            raise ValueError("Forecast publication cannot be in the future")
        if day(item.get("target_date")) <= published.date():
            raise ValueError("Target date must follow publication date")
        if item.get("scenario_kind") not in ("base_target", "scenario_parameter"):
            raise ValueError("Distinguish a base target from a scenario parameter")
        if item.get("direction") not in ("bullish", "bearish", "neutral"):
            raise ValueError("Direction must be bullish, bearish or neutral")
        number(item.get("target_price"), "target_price")
        if any(item.get(k) != asset[k] for k in ("currency", "unit", "quote_type")):
            raise ValueError("Forecast target quote differs from asset registry")
        if item["scenario_kind"] == "scenario_parameter" and not item.get("scenario_label"):
            raise ValueError("Scenario parameter needs an explicit label")
        prior = next((r for r in active_forecasts(db) if r["forecaster_id"] == item["forecaster_id"] and
                      r["family_id"] == item["family_id"] and r["scenario_kind"] == item["scenario_kind"] and
                      r.get("scenario_label") == item.get("scenario_label")), None)
        if prior:
            if item.get("supersedes") != prior["id"] or published <= timestamp(prior["published_at"]):
                raise ValueError("Forecast revision must supersede the latest version and have a later publication")
            if day(item["target_date"]) != day(prior["target_date"]):
                raise ValueError("Changing the target date requires a new forecast family")
            if day(item["target_date"]) <= datetime.now(timezone.utc).date():
                raise ValueError("Do not revise a forecast after its deadline")
            if item["asset"] != prior["asset"]:
                raise ValueError("Changing the asset requires a new forecast family")
        elif item.get("supersedes"):
            raise ValueError("Forecast revision has no predecessor")
    elif name == "price_assessments":
        forecast = next((r for r in active_forecasts(db) if r["id"] == item.get("forecast_id")), None)
        price = next((r for r in records(db, "asset_prices") if r["id"] == item.get("price_id")), None)
        if not forecast or not price or forecast["scenario_kind"] != "base_target":
            raise ValueError("Assessment needs a base target and stored price")
        assessed = timestamp(item.get("assessed_at", ""))
        if assessed > datetime.now(timezone.utc) or assessed.date() <= day(forecast["target_date"]):
            raise ValueError("Assess only after the target date has passed")
        gap = (day(forecast["target_date"]) - day(price["trade_date"])).days
        if not 0 <= gap <= 5 or price["asset"] != forecast["asset"]:
            raise ValueError("Use same-asset close on or within five days before target date")
        if any(price[k] != forecast[k] for k in ("currency", "unit", "quote_type")):
            raise ValueError("Actual price quote differs from forecast")
        actual = number(price["close"], "actual close")
        if abs(item.get("actual_close", -1) - actual) > 1e-9:
            raise ValueError("Actual close differs from referenced price")
        if item.get("actual_trade_date") != price["trade_date"]:
            raise ValueError("Assessment trade date differs from referenced price")
        if price["quote_type"] == "unadjusted_close":
            factor = number(item.get("comparison_factor"), "comparison_factor")
            source_urls({"source_urls": item.get("comparison_source_urls")})
        else:
            factor = 1.0
            if item.get("comparison_factor") not in (None, 1, 1.0):
                raise ValueError("Only unadjusted shares may need a split comparison factor")
        comparable_target = forecast["target_price"] / factor
        if abs(item.get("comparable_target", -1) - comparable_target) > 1e-9:
            raise ValueError("Comparable target does not match original target and split factor")
        bias = comparable_target / actual - 1
        if abs(item.get("signed_bias", 9) - bias) > 1e-9 or abs(item.get("absolute_percentage_error", 9) - abs(bias)) > 1e-9:
            raise ValueError("Assessment error is not reproducible")
        previous = latest_by_key(db, name, lambda r: r["forecast_id"]).get(forecast["id"])
        if previous and item.get("supersedes") != previous["id"]:
            raise ValueError("Assessment correction must supersede the latest assessment")
        if not previous and item.get("supersedes"):
            raise ValueError("Assessment correction has no predecessor")
    elif name == "adjusted_targets":
        forecast = next((r for r in active_forecasts(db) if r["id"] == item.get("forecast_id")), None)
        if not forecast or forecast["scenario_kind"] != "base_target":
            raise ValueError("Adjustment needs a base target")
        if timestamp(item.get("calculated_at", "")) > datetime.now(timezone.utc):
            raise ValueError("Adjustment time cannot be in the future")
        if day(forecast["target_date"]) < timestamp(item["calculated_at"]).date():
            raise ValueError("Cannot create a post-deadline target adjustment")
        number(item.get("adjusted_price"), "adjusted_price")
        ids = item.get("assessment_ids")
        if not isinstance(ids, list) or len(ids) < 5 or len(set(ids)) != len(ids):
            raise ValueError("At least five real assessed samples are needed for a correction")
        assessments = {r["id"]: r for r in records(db, "price_assessments")}
        forecast_by_id = {r["id"]: r for r in records(db, "asset_forecasts")}
        if not set(ids).issubset(assessments):
            raise ValueError("Adjustment references missing assessments")
        peers = [(forecast_by_id[assessments[i]["forecast_id"]], assessments[i]) for i in ids]
        if any(f["forecaster_id"] != forecast["forecaster_id"] or f["asset"] != forecast["asset"] or
               not comparable_horizon(f, forecast) or timestamp(a["assessed_at"]) > timestamp(item["calculated_at"]) or
               timestamp(a["recorded_at"]) > timestamp(item["calculated_at"])
               for f, a in peers):
            raise ValueError("Adjustment profile mixes forecasters, assets, horizons or future assessments")
        if len({f["target_date"] for f, _ in peers}) != len(peers):
            raise ValueError("Adjustment must use distinct realised target dates")
        bias = sum(a["signed_bias"] for _, a in peers) / len(peers)
        expected = forecast["target_price"] / (1 + bias)
        if abs(item["adjusted_price"] - expected) > expected * 1e-9:
            raise ValueError("Adjusted price does not reproduce the declared profile")
    else:
        raise ValueError("Unknown market collection")


def latest_prices(db):
    current = latest_by_key(db, "asset_prices", lambda r: (r["asset"], r["trade_date"]))
    result = []
    for asset in load_assets():
        history = sorted((r for (name, _), r in current.items() if name == asset["id"]), key=lambda r: r["trade_date"])
        if not history:
            result.append({"asset": asset["id"], "name": asset["name"], "status": "missing"})
            continue
        newest = history[-1]
        change = (newest["close"] / history[-2]["close"] - 1) if len(history) > 1 else None
        result.append({"asset": asset["id"], "name": asset["name"], "trade_date": newest["trade_date"],
                       "close": newest["close"], "daily_change": change, "currency": newest["currency"],
                       "unit": newest["unit"], "quote_type": newest["quote_type"],
                       "source_urls": newest["source_urls"], "status": "ok"})
    return result


def horizon(forecast):
    days = horizon_days(forecast)
    return "under_3m" if days < 93 else "3m_to_1y" if days <= 366 else "over_1y"


def horizon_days(forecast):
    return (day(forecast["target_date"]) - datetime.fromisoformat(forecast["published_at"].replace("Z", "+00:00")).date()).days


def comparable_horizon(left, right):
    return horizon(left) == horizon(right) and abs(horizon_days(left) - horizon_days(right)) <= 60


def forecast_stats(db):
    from .ledger import records, timestamp
    assessments = latest_by_key(db, "price_assessments", lambda r: r["forecast_id"])
    groups = {}
    for forecast in active_forecasts(db):
        if forecast["scenario_kind"] != "base_target":
            continue
        cohort = "prospective" if timestamp(forecast["recorded_at"]).date() < day(forecast["target_date"]) else "historical_backfill"
        key = (forecast["forecaster_id"], forecast["asset"], horizon(forecast), cohort)
        g = groups.setdefault(key, {"forecaster_id": key[0], "asset": key[1], "horizon": key[2], "cohort": key[3], "sample_size": 0, "pending": 0, "signed_bias_sum": 0.0, "absolute_error_sum": 0.0})
        assessment = assessments.get(forecast["id"])
        if assessment:
            g["sample_size"] += 1
            g["signed_bias_sum"] += assessment["signed_bias"]
            g["absolute_error_sum"] += assessment["absolute_percentage_error"]
        else:
            g["pending"] += 1
    result = []
    for g in groups.values():
        n = g.pop("sample_size")
        signed = g.pop("signed_bias_sum")
        absolute = g.pop("absolute_error_sum")
        g.update(resolved_sample_size=n, mean_signed_bias=signed / n if n else None,
                 mean_absolute_percentage_error=absolute / n if n else None,
                 sample_note="样本不足，不排名" if n < 30 else "仅同资产、期限、样本口径比较")
        result.append(g)
    return sorted(result, key=lambda r: (r["asset"], r["forecaster_id"], r["horizon"], r["cohort"]))


def adjusted_targets(db, as_of=None):
    """Use only evidence visible at the calculation time, once per target date."""
    from .ledger import records, timestamp
    cutoff = timestamp(as_of) if as_of else datetime.now(timezone.utc)
    visible = lambda row: timestamp(row["recorded_at"]) <= cutoff
    assessments = {}
    for row in records(db, "price_assessments"):
        if visible(row) and timestamp(row["assessed_at"]) <= cutoff:
            assessments[row["forecast_id"]] = row
    forecasts = {r["id"]: r for r in active_forecasts(db, cutoff.isoformat())
                 if visible(r) and timestamp(r["published_at"]) <= cutoff}
    result = []
    for forecast in forecasts.values():
        if forecast["scenario_kind"] != "base_target" or forecast["id"] in assessments or day(forecast["target_date"]) < cutoff.date():
            continue
        peers = [(forecasts[pid], a) for pid, a in assessments.items() if pid in forecasts]
        peers = [(f, a) for f, a in peers if f["forecaster_id"] == forecast["forecaster_id"] and f["asset"] == forecast["asset"]
                 and day(f["target_date"]) < cutoff.date() and comparable_horizon(f, forecast)]
        # Several forecast families aimed at the same market close are one
        # realised outcome, not independent evidence. Match the nearest lead time.
        by_target_date = {}
        for old, assessment in peers:
            key = old["target_date"]
            prior = by_target_date.get(key)
            if prior is None or (abs(horizon_days(old) - horizon_days(forecast)), old["published_at"], old["id"]) < \
                    (abs(horizon_days(prior[0]) - horizon_days(forecast)), prior[0]["published_at"], prior[0]["id"]):
                by_target_date[key] = (old, assessment)
        peers = [by_target_date[key] for key in sorted(by_target_date)]
        n = len(peers)
        bias = sum(a["signed_bias"] for _, a in peers) / n if n else None
        mae = sum(a["absolute_percentage_error"] for _, a in peers) / n if n else None
        corrected = forecast["target_price"] / (1 + bias) if n >= 5 and bias is not None and bias > -1 else None
        result.append({"forecast_id": forecast["id"], "forecaster_id": forecast["forecaster_id"], "asset": forecast["asset"],
                       "target_date": forecast["target_date"], "as_of": cutoff.isoformat(), "raw_target": forecast["target_price"],
                       "adjusted_target": corrected, "illustrative_band": [corrected * (1 - mae), corrected * (1 + mae)] if corrected is not None else None,
                       "mean_signed_bias": bias, "mean_absolute_percentage_error": mae, "resolved_sample_size": n,
                       "historical_backfill_samples": sum(1 for f, _ in peers if date.fromisoformat(f["recorded_at"][:10]) >= day(f["target_date"])),
                       "assessment_ids": [a["id"] for _, a in peers],
                       "status": "calculated" if corrected is not None else "insufficient_history",
                       "note": "误差带为历史平均绝对误差的示意范围，不是统计置信区间；不做跨资产合成。"})
    return result


def consensus_targets(db, as_of=None):
    """Combine same-date targets only when each included forecaster has a track record."""
    from .ledger import timestamp
    cutoff = timestamp(as_of) if as_of else datetime.now(timezone.utc)
    forecasts = {r["id"]: r for r in active_forecasts(db, cutoff.isoformat())
                 if timestamp(r["recorded_at"]) <= cutoff and timestamp(r["published_at"]) <= cutoff}
    adjusted = {r["forecast_id"]: r for r in adjusted_targets(db, cutoff.isoformat())}
    groups = {}
    for forecast in forecasts.values():
        row = adjusted.get(forecast["id"])
        if row is None:
            continue
        key = (forecast["asset"], forecast["target_date"], forecast["currency"],
               forecast["unit"], forecast["quote_type"])
        groups.setdefault(key, []).append((forecast, row))
    result = []
    for key, entries in sorted(groups.items()):
        # One institution contributes at most one view. Multiple teams from the
        # same bank are not independent votes; prefer the latest publication.
        by_institution = {}
        for forecast, row in entries:
            institution = forecast["institution"].strip().casefold()
            prior = by_institution.get(institution)
            if prior is None or forecast["published_at"] > prior[0]["published_at"]:
                by_institution[institution] = (forecast, row)
        entries = sorted(by_institution.values(), key=lambda pair: pair[0]["institution"])
        components = []
        for forecast, row in entries:
            n = row["resolved_sample_size"]
            mae = row["mean_absolute_percentage_error"]
            # Shrink small samples and avoid an infinite weight for zero error.
            strength = n / (n + 10) / (0.05 + mae) if row["adjusted_target"] is not None else None
            components.append({"forecast_id": forecast["id"], "institution": forecast["institution"],
                               "forecaster_id": forecast["forecaster_id"], "published_at": forecast["published_at"],
                               "raw_target": row["raw_target"], "adjusted_target": row["adjusted_target"],
                               "mean_signed_bias": row["mean_signed_bias"], "mean_absolute_percentage_error": mae,
                               "resolved_sample_size": n, "historical_backfill_samples": row["historical_backfill_samples"],
                               "assessment_ids": row["assessment_ids"], "source_urls": forecast["source_urls"],
                               "weight": strength})
        eligible = [c for c in components if c["weight"] is not None]
        total_weight = sum(c["weight"] for c in eligible)
        enough = len(eligible) >= 2
        for component in components:
            component["weight"] = component["weight"] / total_weight if enough and component["weight"] is not None and total_weight else None
        result.append({"asset": key[0], "target_date": key[1], "as_of": cutoff.isoformat(), "currency": key[2],
                       "unit": key[3], "quote_type": key[4],
                       "raw_equal_weight_mean": sum(c["raw_target"] for c in components) / len(components),
                       "own_estimate": sum(c["adjusted_target"] * c["weight"] for c in eligible) if enough else None,
                       "status": "calculated" if enough else "insufficient_verified_history",
                       "eligible_institutions": len(eligible), "institutions": len(components),
                       "components": components,
                       "method": "Per forecaster/asset/horizon: target/(1+mean signed bias); institutional weight proportional to [n/(n+10)]/[0.05+historical MAPE]. At least 5 assessed forecasts per forecaster and 2 independent institutions. Raw mean is not a calibrated estimate."})
    return result


def record_adjusted(db):
    from .ledger import ingest, records, utcnow
    entries = []
    for row in adjusted_targets(db):
        if row["status"] != "calculated":
            continue
        signature = json.dumps([row["forecast_id"], sorted(row["assessment_ids"])], sort_keys=True)
        ident = "adjusted-" + hashlib.sha256(signature.encode()).hexdigest()[:24]
        forecast = next(f for f in active_forecasts(db) if f["id"] == row["forecast_id"])
        assessed = {a["id"]: a for a in records(db, "price_assessments")}
        entries.append({"id": ident, "forecast_id": row["forecast_id"], "calculated_at": utcnow(),
                        "adjusted_price": row["adjusted_target"], "illustrative_band": row["illustrative_band"],
                        "mean_signed_bias": row["mean_signed_bias"], "mean_absolute_percentage_error": row["mean_absolute_percentage_error"],
                        "assessment_ids": row["assessment_ids"],
                        "source_urls": list(dict.fromkeys(forecast["source_urls"] + [u for i in row["assessment_ids"] for u in assessed[i]["source_urls"] + assessed[i].get("comparison_source_urls", [])]))})
    # Stable IDs mean reruns must not change their payload. Omit existing snapshots.
    prior = {r["id"] for r in records(db, "adjusted_targets")}
    return ingest(db, {"adjusted_targets": [e for e in entries if e["id"] not in prior]})


def assess_due(db):
    from .ledger import ingest, records, utcnow
    today = datetime.now(timezone.utc).date()
    prices = latest_by_key(db, "asset_prices", lambda r: (r["asset"], r["trade_date"]))
    existing = latest_by_key(db, "price_assessments", lambda a: a["forecast_id"])
    generated = []
    skipped = []
    for forecast in active_forecasts(db):
        if forecast["scenario_kind"] != "base_target" or day(forecast["target_date"]) >= today:
            continue
        choices = [r for (asset, d), r in prices.items() if asset == forecast["asset"] and 0 <= (day(forecast["target_date"]) - day(d)).days <= 5 and
                   all(r[k] == forecast[k] for k in ("currency", "unit", "quote_type"))]
        if not choices:
            skipped.append({"forecast_id": forecast["id"], "reason": "No same-quote close within five days before deadline"})
            continue
        price = max(choices, key=lambda r: r["trade_date"])
        if day(forecast["target_date"]).weekday() < 5 and price["trade_date"] != forecast["target_date"]:
            skipped.append({"forecast_id": forecast["id"], "reason": "No target-day close; weekday market holidays require manual review"})
            continue
        if price["quote_type"] == "unadjusted_close":
            skipped.append({"forecast_id": forecast["id"], "reason": "Unadjusted shares require a reviewed split factor and corporate-action source; ingest assessment manually"})
            continue
        previous = existing.get(forecast["id"])
        if previous and previous["price_id"] == price["id"]:
            continue
        bias = forecast["target_price"] / price["close"] - 1
        ident = "pa-" + hashlib.sha256(f'{forecast["id"]}:{price["id"]}'.encode()).hexdigest()[:24]
        generated.append({"id": ident, "forecast_id": forecast["id"], "assessed_at": utcnow(),
                          "price_id": price["id"], "actual_close": price["close"], "actual_trade_date": price["trade_date"],
                          "comparable_target": forecast["target_price"],
                          "signed_bias": bias, "absolute_percentage_error": abs(bias), "source_urls": price["source_urls"]})
        if previous:
            generated[-1]["supersedes"] = previous["id"]
    added = ingest(db, {"price_assessments": generated}) if generated else {"price_assessments": 0}
    return {"assessed": added["price_assessments"], "skipped": skipped}


def derive_gold(db):
    from .ledger import ingest, records, utcnow
    prices = latest_by_key(db, "asset_prices", lambda r: (r["asset"], r["trade_date"]))
    generated = []
    for (asset, d), gold in prices.items():
        fx = prices.get(("usdcny", d))
        previous = prices.get(("xaucnyg", d))
        if asset == "xauusd" and fx and (not previous or previous.get("derived_from") != [gold["id"], fx["id"]]):
            signature = f'{d}:{gold["id"]}:{fx["id"]}'
            generated.append({"id": "gold-cnyg-" + hashlib.sha256(signature.encode()).hexdigest()[:24], "asset": "xaucnyg", "trade_date": d,
                              "close": gold["close"] * fx["close"] / TROY_OUNCE_GRAMS,
                              "currency": "CNY", "unit": "gram", "quote_type": "derived_spot_reference",
                              "observed_at": utcnow(), "source_urls": list(dict.fromkeys(gold["source_urls"] + fx["source_urls"])),
                              "derived_from": [gold["id"], fx["id"]], "method": "USD per troy ounce × CNY per USD ÷ 31.1034768; same-date references, not domestic retail gold"})
            if previous:
                generated[-1]["supersedes"] = previous["id"]
    return ingest(db, {"asset_prices": generated}) if generated else {"asset_prices": 0}


def import_price_csv(db, path):
    """Import source-attributed, reviewed closes without inventing market data."""
    from .ledger import ingest, records, utcnow
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"asset", "trade_date", "close", "currency", "unit", "quote_type", "source_url"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise ValueError(f"Price CSV needs columns {sorted(required)}")
        rows = list(reader)
    prior_ids = {r["id"] for r in records(db, "asset_prices")}
    incoming_ids = set()
    generated = []
    for row in rows:
        asset, trade_date, url = row["asset"].strip(), row["trade_date"].strip(), row["source_url"].strip()
        close = number(float(row["close"]), "close")
        signature = json.dumps([asset, trade_date, close, url], separators=(",", ":"))
        ident = "price-" + hashlib.sha256(signature.encode()).hexdigest()[:24]
        if ident in prior_ids or ident in incoming_ids:
            continue
        incoming_ids.add(ident)
        generated.append({"id": ident, "asset": asset, "trade_date": trade_date, "close": close,
                          "currency": row["currency"].strip(), "unit": row["unit"].strip(),
                          "quote_type": row["quote_type"].strip(), "observed_at": utcnow(),
                          "source_urls": [url], "source_asof": row.get("source_asof", "").strip(),
                          **({"supersedes": row["supersedes"].strip()} if row.get("supersedes", "").strip() else {})})
    return ingest(db, {"asset_prices": generated}) if generated else {"asset_prices": 0}

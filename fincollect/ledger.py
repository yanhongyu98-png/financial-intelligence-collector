"""Append-only investment research ledger. Standard library; no API key needed."""
import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
COLLECTIONS = ("intelligence", "predictions", "trends", "opportunities", "assessments", "runs",
               "asset_prices", "asset_forecasts", "price_assessments", "adjusted_targets",
               "forecast_candidates", "forecast_candidate_reviews")


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def timestamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timestamps must include a timezone")
    return result.astimezone(timezone.utc)


def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    for name in COLLECTIONS:
        db.execute(f"CREATE TABLE IF NOT EXISTS {name} (id TEXT PRIMARY KEY, recorded_at TEXT NOT NULL, payload TEXT NOT NULL)")
        for operation in ("UPDATE", "DELETE"):
            db.execute(f"CREATE TRIGGER IF NOT EXISTS {name}_no_{operation.lower()} BEFORE {operation} ON {name} BEGIN SELECT RAISE(ABORT, 'Append-only: add a new version instead'); END")
    db.commit()
    return db


def records(db, name):
    return [dict(json.loads(row["payload"]), recorded_at=row["recorded_at"]) for row in db.execute(f"SELECT * FROM {name} ORDER BY recorded_at, rowid")]


def validate(db, name, item):
    if name in ("forecast_candidates", "forecast_candidate_reviews"):
        from .forecast_discovery import validate_record
        return validate_record(db, name, item)
    if name in ("asset_prices", "asset_forecasts", "price_assessments", "adjusted_targets"):
        from .market import validate_record
        return validate_record(db, name, item)
    required = {
        "intelligence": ("id", "topic", "published_at", "source_urls", "summary", "speed_score", "scale_score"),
        "predictions": ("id", "prediction_family_id", "institution", "domain", "prediction_type", "horizon_bucket", "published_at", "due_at", "claim", "metric", "baseline", "success_rule", "source_urls"),
        "trends": ("id", "topic", "stage", "summary", "source_urls"),
        "opportunities": ("id", "asset", "thesis", "risks", "next_check", "source_urls"),
        "assessments": ("id", "prediction_id", "assessed_at", "outcome", "actual", "reason", "source_urls"),
        "runs": ("id", "cutoff_at", "report_file", "coverage", "status"),
    }[name]
    missing = [key for key in required if key not in item or item[key] is None or item[key] == "" or item[key] == []]
    if missing:
        raise ValueError(f"{name}: missing {missing}")
    if not isinstance(item["id"], str):
        raise ValueError("id must be a string")
    if "source_urls" in item:
        urls = item["source_urls"]
        if not isinstance(urls, list) or not all(isinstance(u, str) and u.startswith(("https://", "http://")) for u in urls):
            raise ValueError("source_urls must contain original HTTP(S) evidence links")
    for key in ("published_at", "due_at", "assessed_at", "cutoff_at"):
        if key in item:
            timestamp(item[key])
    for key in ("published_at", "assessed_at", "cutoff_at"):
        if key in item and timestamp(item[key]) > datetime.now(timezone.utc):
            raise ValueError(f"{key} cannot be in the future")
    if name == "intelligence":
        for key in ("speed_score", "scale_score"):
            if type(item[key]) is not int or not 1 <= item[key] <= 5:
                raise ValueError(f"{key} must be an integer from 1 to 5")
    if name == "predictions":
        if timestamp(item["due_at"]) <= timestamp(item["published_at"]):
            raise ValueError("Prediction deadline must follow publication")
        if any(p["institution"] == item["institution"] and p["prediction_family_id"] == item["prediction_family_id"] for p in records(db, "predictions")):
            raise ValueError("Record revisions in intelligence; do not count the same prediction family twice")
    if name == "assessments":
        pred = db.execute("SELECT payload, recorded_at FROM predictions WHERE id = ?", (item["prediction_id"],)).fetchone()
        if pred is None:
            raise ValueError("Assessment has no recorded prediction")
        if item["outcome"] not in ("correct", "incorrect", "unscorable"):
            raise ValueError("Invalid outcome")
        if timestamp(item["assessed_at"]) < timestamp(json.loads(pred["payload"])["due_at"]):
            raise ValueError("Do not score a prediction before its deadline")
        previous = [a for a in records(db, "assessments") if a["prediction_id"] == item["prediction_id"]]
        if previous:
            if item.get("supersedes") != previous[-1]["id"]:
                raise ValueError("Assessment correction must explicitly supersede the latest assessment")
            if timestamp(item["assessed_at"]) < timestamp(previous[-1]["assessed_at"]):
                raise ValueError("Correction time cannot precede the original assessment")
    if name == "runs":
        if item["status"] not in ("complete", "partial", "failed"):
            raise ValueError("Invalid run status")
        if not isinstance(item["coverage"], list):
            raise ValueError("coverage must be a list of checked sources and their results")


def ingest(db, bundle):
    if not isinstance(bundle, dict) or set(bundle) - set(COLLECTIONS):
        raise ValueError("Bundle keys must be ledger collection names")
    added = {}
    with db:
        for name in COLLECTIONS:
            items = bundle.get(name, [])
            if not isinstance(items, list):
                raise ValueError(f"{name} must be a list")
            added[name] = 0
            for item in items:
                serialized = json.dumps(item, ensure_ascii=False, sort_keys=True, allow_nan=False)
                prior = db.execute(f"SELECT payload FROM {name} WHERE id = ?", (item["id"],)).fetchone()
                if prior:
                    if prior["payload"] != serialized:
                        raise ValueError(f"Cannot overwrite {name}/{item['id']}; append a new version")
                    continue
                validate(db, name, item)
                db.execute(f"INSERT INTO {name} VALUES (?, ?, ?)", (item["id"], utcnow(), serialized))
                added[name] += 1
    return added


def statistics(db, as_of=None):
    now = timestamp(as_of) if as_of else datetime.now(timezone.utc)
    predictions = {p["id"]: p for p in records(db, "predictions") if timestamp(p["recorded_at"]) <= now}
    latest = {}
    for a in records(db, "assessments"):
        if timestamp(a["recorded_at"]) <= now and timestamp(a["assessed_at"]) <= now:
            latest[a["prediction_id"]] = a
    groups = {}
    for pid, p in predictions.items():
        # Backfills are kept separate from predictions captured before their deadline.
        cohort = "prospective" if timestamp(p["recorded_at"]) < timestamp(p["due_at"]) else "historical_backfill"
        key = (p["institution"], p["domain"], p["horizon_bucket"], cohort, p["prediction_type"])
        g = groups.setdefault(key, {"institution": key[0], "domain": key[1], "horizon": key[2], "cohort": key[3], "prediction_type": key[4], "correct": 0, "incorrect": 0, "pending": 0, "unscorable": 0, "first_published_at": p["published_at"], "last_published_at": p["published_at"]})
        if timestamp(p["published_at"]) < timestamp(g["first_published_at"]):
            g["first_published_at"] = p["published_at"]
        if timestamp(p["published_at"]) > timestamp(g["last_published_at"]):
            g["last_published_at"] = p["published_at"]
        a = latest.get(pid)
        state = a["outcome"] if a and timestamp(p["due_at"]) <= now else "pending"
        g[state] += 1
    result = []
    for key in sorted(groups):
        g = groups[key]
        n = g["correct"] + g["incorrect"]
        g["resolved_sample_size"] = n
        g["accuracy"] = g["correct"] / n if n else None
        g["sample_note"] = "样本不足，不排名" if n < 30 else "仅在相同领域、期限及记录口径内比较"
        result.append(g)
    return result


def context(db):
    from .market import latest_prices, adjusted_targets, consensus_targets
    from .forecast_discovery import candidate_queue
    assessed = {a["prediction_id"] for a in records(db, "assessments")}
    now = datetime.now(timezone.utc)
    return {
        "last_runs": records(db, "runs")[-7:],
        "recent_intelligence": records(db, "intelligence")[-60:],
        "due_predictions": [p for p in records(db, "predictions") if p["id"] not in assessed and timestamp(p["due_at"]) <= now],
        "recent_trends": records(db, "trends")[-40:],
        "recent_opportunities": records(db, "opportunities")[-40:],
        "institution_stats": statistics(db),
        "asset_prices": latest_prices(db),
        "adjusted_targets": adjusted_targets(db),
        "consensus_targets": consensus_targets(db),
        "forecast_candidate_queue": candidate_queue(db)[-30:],
    }


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(".data/research.sqlite3"))
    parser.add_argument("--assets-config", type=Path, default=Path("config/assets.json"))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("context")
    sub.add_parser("stats")
    sub.add_parser("assets", help="List configured tracked assets")
    sub.add_parser("prices", help="Latest verified closes and day changes")
    sub.add_parser("forecast-stats", help="Asset forecast error and bias by forecaster")
    adjusted_command = sub.add_parser("adjusted", help="Bias-corrected pending targets, where samples suffice")
    adjusted_command.add_argument("--as-of", help="Timezone-aware ISO timestamp; use only ledger records visible by this time")
    consensus_command = sub.add_parser("consensus", help="Same-date institutional targets and calibrated consensus")
    consensus_command.add_argument("--as-of", help="Timezone-aware ISO timestamp; use only ledger records visible by this time")
    scan = sub.add_parser("scan-forecast-events", help="Extract attributed S&P target candidates from new collector events")
    scan.add_argument("--collector-db", type=Path, required=True)
    scan.add_argument("--after", type=int, required=True)
    scan.add_argument("--until", type=int)
    scan.add_argument("--limit", type=int, default=100)
    scan.add_argument("--fake-ip-cidr", action="append", default=[])
    sub.add_parser("forecast-candidates", help="Show extracted targets and reviewed status")
    sub.add_parser("assess-due", help="Assess matured base targets against stored closes")
    sub.add_parser("derive-gold", help="Convert same-date USD/oz gold and USD/CNY to CNY/g")
    fetch_prices = sub.add_parser("fetch-prices", help="Fetch attributed public gold spot and ECB FX references")
    fetch_prices.add_argument("--fake-ip-cidr", action="append", default=[], help="Trusted HTTPS fake-IP DNS pool, 198.18.0.0/15 or a subnet")
    sub.add_parser("record-adjusted", help="Append auditable adjusted-target snapshots")
    csv_import = sub.add_parser("price-csv", help="Import reviewed daily prices with original source URLs")
    csv_import.add_argument("file", type=Path)
    p = sub.add_parser("ingest")
    p.add_argument("bundle", type=Path)
    args = parser.parse_args()
    from . import market
    market.ASSETS_CONFIG = args.assets_config
    db = connect(args.db)
    try:
        if args.command == "init":
            result = {"database": str(args.db), "collections": COLLECTIONS}
        elif args.command == "ingest":
            result = ingest(db, json.loads(args.bundle.read_text(encoding="utf-8-sig")))
        elif args.command == "stats":
            result = statistics(db)
        elif args.command in ("assets", "prices", "forecast-stats", "adjusted", "consensus", "scan-forecast-events", "forecast-candidates", "assess-due", "derive-gold", "fetch-prices", "record-adjusted", "price-csv"):
            from . import market
            from . import forecast_discovery
            from . import reference_prices
            from .http import Client
            result = {
                "assets": lambda: market.load_assets(),
                "prices": lambda: market.latest_prices(db),
                "forecast-stats": lambda: market.forecast_stats(db),
                "adjusted": lambda: market.adjusted_targets(db, args.as_of),
                "consensus": lambda: market.consensus_targets(db, args.as_of),
                "scan-forecast-events": lambda: forecast_discovery.scan_events(db, args.collector_db, after=args.after,
                    until=args.until, limit=args.limit, fake_ip_cidrs=args.fake_ip_cidr),
                "forecast-candidates": lambda: forecast_discovery.candidate_queue(db),
                "assess-due": lambda: market.assess_due(db),
                "derive-gold": lambda: market.derive_gold(db),
                "fetch-prices": lambda: reference_prices.fetch_reference_prices(db, client=Client(fake_ip_cidrs=args.fake_ip_cidr)),
                "record-adjusted": lambda: market.record_adjusted(db),
                "price-csv": lambda: market.import_price_csv(db, args.file),
            }[args.command]()
        else:
            result = context(db)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == "scan-forecast-events" and result["status"] == "partial":
            raise SystemExit(2)
        if args.command == "fetch-prices":
            raise SystemExit({"complete": 0, "partial": 2, "failed": 3}[result["status"]])
    finally:
        db.close()


if __name__ == "__main__":
    main()

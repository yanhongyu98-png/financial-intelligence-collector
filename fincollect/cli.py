import argparse
import json
import sys
from pathlib import Path

from . import store
from .collector import collect, export_report, load_config, locked
from .http import Client


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Public financial-research metadata collector; no API keys required")
    parser.add_argument("--config", default="config/sources.json")
    parser.add_argument("--db", default=".data/collector.sqlite3")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sources", help="Validate and list configured publishers without network access")
    run = sub.add_parser("collect", help="Check publishers, persist changes and export results")
    run.add_argument("--source", action="append", help="Source ID, repeatable")
    run.add_argument("--out", help="Output directory; defaults to .data/reports/<run_id>")
    run.add_argument("--timeout", type=int, default=20)
    run.add_argument("--delay", type=float, default=1.0)
    run.add_argument("--retries", type=int, default=1)
    run.add_argument("--enrich", type=int, default=0, help="Fetch metadata from at most N article pages (0..20)")
    run.add_argument("--ca-file", help="Trusted CA bundle; TLS verification is never disabled")
    sub.add_parser("status", help="Inspect the last run without network access")
    exp = sub.add_parser("export", help="Re-export the latest completed run without fetching")
    exp.add_argument("--out", required=True)
    events = sub.add_parser("events", help="Recover all discovery events, including interrupted runs, as JSONL")
    events.add_argument("--after", type=int, default=0, help="Exclusive event ID cursor")
    args = parser.parse_args(argv)
    try:
        if args.command == "sources":
            sources = load_config(args.config)
            print(json.dumps(sources, ensure_ascii=False, indent=2))
            return 0
        if args.command == "collect":
            if not (1 <= args.timeout <= 60 and 0 <= args.retries <= 3 and 0 <= args.enrich <= 20 and 0 <= args.delay <= 60):
                raise ValueError("Invalid request timeout, retry, enrichment or delay limit")
            sources = [s for s in load_config(args.config) if s.get("enabled", True)]
            if args.source:
                unknown = set(args.source) - {s["id"] for s in sources}
                if unknown:
                    raise ValueError(f"Unknown or disabled source IDs: {sorted(unknown)}")
                sources = [s for s in sources if s["id"] in args.source]
            if not sources:
                raise ValueError("No enabled sources selected")
            with locked(args.db):
                db = store.connect(args.db)
                try:
                    report = collect(db, sources, Client(args.timeout, args.delay, retries=args.retries, ca_file=args.ca_file), args.enrich)
                    directory = args.out or str(Path(args.db).parent / "reports" / report["run_id"])
                    export_report(report, directory)
                finally:
                    db.close()
            print(json.dumps({"run_id": report["run_id"], "status": report["status"], "counts": report["counts"], "sources": report["sources"], "output": str(Path(directory).resolve())}, ensure_ascii=False, indent=2))
            return {"complete": 0, "partial": 2, "failed": 3}[report["status"]]
        db = store.connect(args.db)
        try:
            if args.command == "events":
                for row in db.execute("SELECT * FROM discovery_events WHERE event_id > ? ORDER BY event_id", (args.after,)):
                    print(json.dumps({**json.loads(row["payload"]), "event_id": row["event_id"], "run_id": row["run_id"]}, ensure_ascii=False))
                return 0
            report = store.latest_run(db)
            if not report:
                print(json.dumps({"status": "not_run", "message": "No completed collection run exists"}))
                return 1
            if args.command == "export":
                print(export_report(report, args.out))
            else:
                print(json.dumps({k: v for k, v in report.items() if k != "items"}, ensure_ascii=False, indent=2))
            return 0
        finally:
            db.close()
    except (ValueError, OSError, RuntimeError, KeyError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

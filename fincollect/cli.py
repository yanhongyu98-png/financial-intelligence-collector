import argparse
import json
import sqlite3
import sys
from pathlib import Path

from . import store
from .collector import collect, export_report, load_config, locked
from .http import Client
from .maintenance import SUCCESS, health, snapshot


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
    run.add_argument("--retry-failed", action="store_true", help="Retry only sources whose latest recorded attempt failed")
    run.add_argument("--out", help="Output directory; defaults to .data/reports/<run_id>")
    run.add_argument("--timeout", type=int, default=20)
    run.add_argument("--delay", type=float, default=1.0)
    run.add_argument("--retries", type=int, default=1)
    run.add_argument("--enrich", type=int, default=0, help="Fetch metadata from at most N article pages (0..20)")
    run.add_argument("--ca-file", help="Trusted CA bundle; TLS verification is never disabled")
    run.add_argument("--fake-ip-cidr", action="append", default=[], metavar="CIDR",
                     help="Opt in to a trusted fake-IP DNS pool within 198.18.0.0/15; HTTPS hostnames only; repeatable")
    sub.add_parser("status", help="Inspect the last run without network access")
    audit = sub.add_parser("audit", help="Read-only counts and health across collector and research databases")
    audit.add_argument("--research-db", required=True, help="Existing research ledger path; never created by audit")
    exp = sub.add_parser("export", help="Re-export the latest completed run without fetching")
    exp.add_argument("--out", required=True)
    events = sub.add_parser("events", help="Recover all discovery events, including interrupted runs, as JSONL")
    events.add_argument("--after", type=int, default=0, help="Exclusive event ID cursor")
    events.add_argument("--until", type=int, help="Inclusive upper cursor, e.g. event_cursor from health")
    events.add_argument("--limit", type=int, help="Maximum JSONL records per page (1..10000); omitted exports all")
    brief_queue = sub.add_parser("brief-queue", help="Page only new/updated high-attention remarks with review state")
    brief_queue.add_argument("--after", type=int, default=0)
    brief_queue.add_argument("--until", type=int)
    brief_queue.add_argument("--limit", type=int, default=100)
    brief_queue.add_argument("--status", choices=("pending", "approved", "rejected", "all"), default="pending")
    brief_review = sub.add_parser("brief-review", help="Append an original-page inclusion review")
    brief_review.add_argument("--event-id", type=int, required=True)
    brief_review.add_argument("--decision", choices=("approved", "rejected"), required=True)
    brief_review.add_argument("--reason", required=True)
    brief_review.add_argument("--original-url", required=True)
    brief_review.add_argument("--reviewer", required=True)
    check = sub.add_parser("health", help="Inspect source failures, overdue checks and the event cursor; offline")
    check.add_argument("--stale-hours", type=float, default=36, help="Hours since last successful check (0 < N <= 8760)")
    backup = sub.add_parser("backup", help="Create a verified SQLite snapshot without overwriting files")
    backup.add_argument("--out", required=True, help="New snapshot file")
    restore = sub.add_parser("restore", help="Restore a verified snapshot to a new --db path; never overwrite")
    restore.add_argument("--from", dest="backup_file", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "sources":
            sources = load_config(args.config)
            print(json.dumps(sources, ensure_ascii=False, indent=2))
            return 0
        if args.command == "audit":
            from .audit import audit as audit_records
            sources = [s for s in load_config(args.config) if s.get("enabled", True)]
            print(json.dumps(audit_records(args.db, args.research_db, sources), ensure_ascii=False, indent=2))
            return 0
        if args.command in ("backup", "restore"):
            with locked(args.db):
                result = snapshot(args.db, args.out) if args.command == "backup" else snapshot(args.backup_file, args.db)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "brief-review":
            from . import brief_review as review_log
            if not Path(args.db).is_file():
                raise ValueError("Cannot review without an existing collector database")
            with locked(args.db):
                inspected = store.open_existing(args.db)
                inspected.close()
                db = store.connect(args.db)
                try:
                    result = review_log.record(db, event_id=args.event_id, decision=args.decision,
                                               reason=args.reason, original_url=args.original_url,
                                               reviewer=args.reviewer)
                finally:
                    db.close()
            print(json.dumps(result, ensure_ascii=False, indent=2))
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
            client = Client(args.timeout, args.delay, retries=args.retries, ca_file=args.ca_file,
                            fake_ip_cidrs=args.fake_ip_cidr)
            with locked(args.db):
                if args.retry_failed and not Path(args.db).is_file():
                    raise ValueError("Cannot retry without an existing collector database; run collect first")
                db = store.connect(args.db)
                try:
                    if args.retry_failed:
                        latest = store.latest_source_results(db, sources)
                        sources = [s for s in sources if s["id"] in latest and latest[s["id"]]["status"] not in SUCCESS]
                        if not sources:
                            print(json.dumps({"status": "nothing_to_retry", "sources": []}))
                            return 0
                    report = collect(db, sources, client, args.enrich)
                    directory = args.out or str(Path(args.db).parent / "reports" / report["run_id"])
                    export_report(report, directory)
                finally:
                    db.close()
            print(json.dumps({"run_id": report["run_id"], "status": report["status"], "counts": report["counts"], "sources": report["sources"], "output": str(Path(directory).resolve())}, ensure_ascii=False, indent=2))
            return {"complete": 0, "partial": 2, "failed": 3}[report["status"]]
        if args.command == "events":
            if not 0 <= args.after <= 2**63 - 1:
                raise ValueError("Invalid event cursor")
            if args.limit is not None and not 1 <= args.limit <= 10000:
                raise ValueError("Event page limit must be 1..10000")
            if args.until is not None and not args.after <= args.until <= 2**63 - 1:
                raise ValueError("Upper event cursor must be at least after and fit a SQLite integer")
        if args.command == "health" and not 0 < args.stale_hours <= 8760:
            raise ValueError("stale-hours must be greater than 0 and at most 8760")
        db = store.open_existing(args.db)
        try:
            if args.command == "health":
                sources = [s for s in load_config(args.config) if s.get("enabled", True)]
                if not sources:
                    raise ValueError("No enabled sources configured")
                result = health(db, sources, args.stale_hours)
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0 if result["status"] == "healthy" else 2
            if args.command == "events":
                upper = args.until if args.until is not None else db.execute("SELECT COALESCE(MAX(event_id), 0) FROM discovery_events").fetchone()[0]
                query = "SELECT * FROM discovery_events WHERE event_id > ? AND event_id <= ? ORDER BY event_id LIMIT ?"
                for row in db.execute(query, (args.after, upper, args.limit if args.limit is not None else -1)):
                    print(json.dumps({**json.loads(row["payload"]), "event_id": row["event_id"], "run_id": row["run_id"]}, ensure_ascii=False))
                return 0
            if args.command == "brief-queue":
                from . import brief_review as review_log
                result = review_log.queue(db, after=args.after, until=args.until,
                                          limit=args.limit, status=args.status)
                print(json.dumps(result, ensure_ascii=False, indent=2))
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
    except (ValueError, OSError, RuntimeError, KeyError, sqlite3.Error) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

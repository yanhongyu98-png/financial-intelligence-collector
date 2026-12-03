"""Extract a review queue without promoting unverified prose into accuracy data."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from fincollect import forecast_discovery, ledger, market, store


URL = "https://www.jpmorgan.com/insights/global-research/equities/outlook"


class StubClient:
    def __init__(self, body=None, error=None):
        self.body, self.error = body, error

    def get(self, url):
        if self.error:
            raise self.error
        return SimpleNamespace(body=self.body)


class ForecastDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.db = ledger.connect(root / "research.sqlite3")
        self.collector_path = root / "collector.sqlite3"
        self.collector = store.connect(self.collector_path)

    def tearDown(self):
        self.collector.close()
        self.db.close()
        self.temp.cleanup()

    def event(self, change="new"):
        event = {"source_id": "jpmorgan-sitemap", "url": URL, "title": "2027 equities outlook",
                 "published_at": None, "content_type": "web", "change": change}
        cursor = self.collector.execute("INSERT INTO discovery_events(run_id,payload) VALUES (?,?)",
                                        ("trial", store.encode(event)))
        self.collector.commit()
        return cursor.lastrowid

    def test_year_is_not_mistaken_for_target_price(self):
        text = "Our S&P 500 target for 2027 is 8,700, based on expected earnings."
        found = forecast_discovery.extract_sp500_targets(text)
        self.assertEqual([r["proposed_target_price"] for r in found], [8700])
        self.assertEqual(forecast_discovery.extract_sp500_targets("S&P 500 earnings are 458 dollars"), [])

    def test_new_event_creates_candidate_and_review_links_formal_forecast(self):
        self.event("baseline")
        self.event("new")
        page = b"<html><head><title>Equities outlook</title></head><body>Our S&amp;P 500 target for 2027 is 8,700.</body></html>"
        result = forecast_discovery.scan_events(self.db, self.collector_path, after=0, client=StubClient(page))
        self.assertEqual(result["candidates_added"], 1)
        self.assertEqual(result["next_after"], 2)
        self.assertEqual(forecast_discovery.scan_events(self.db, self.collector_path, after=0, client=StubClient(page))["candidates_added"], 0)
        candidate = forecast_discovery.candidate_queue(self.db)[0]
        self.assertEqual(candidate["review_status"], "pending_original_review")
        self.assertIsNone(candidate["current_review"])
        self.assertEqual(market.consensus_targets(self.db), [])

        spec = market.registry()["sp500"]
        published = datetime.now(timezone.utc) - timedelta(days=1)
        forecast = {"id": "reviewed-target", "family_id": "research-2027", "forecaster_id": "research-team",
                    "forecaster_name": "Research Team", "institution": "J.P. Morgan",
                    "claim": "Reviewed S&P 500 target", "published_at": published.isoformat(),
                    "target_date": (published + timedelta(days=45)).date().isoformat(), "asset": "sp500",
                    "direction": "bullish", "target_price": 8700, "currency": spec["currency"],
                    "unit": spec["unit"], "quote_type": spec["quote_type"],
                    "scenario_kind": "base_target", "source_urls": [URL]}
        review = {"id": "candidate-review-1", "candidate_id": candidate["id"], "decision": "accepted",
                  "reviewed_at": datetime.now(timezone.utc).isoformat(), "reason": "Verified speaker and year-end horizon in original",
                  "forecast_id": forecast["id"], "source_urls": [URL]}
        with self.assertRaisesRegex(ValueError, "matching sourced formal forecast"):
            ledger.ingest(self.db, {"asset_forecasts": [dict(forecast, target_price=9000)],
                                    "forecast_candidate_reviews": [review]})
        self.assertEqual(ledger.records(self.db, "asset_forecasts"), [])
        ledger.ingest(self.db, {"asset_forecasts": [forecast], "forecast_candidate_reviews": [review]})
        self.assertEqual(forecast_discovery.candidate_queue(self.db)[0]["current_review"]["decision"], "accepted")

    def test_fetch_failure_preserves_cursor_and_does_not_create_candidate(self):
        self.event("new")
        result = forecast_discovery.scan_events(self.db, self.collector_path, after=0,
                                                client=StubClient(error=OSError("network unavailable")))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["next_after"], 0)
        self.assertEqual(forecast_discovery.candidate_queue(self.db), [])


if __name__ == "__main__":
    unittest.main()

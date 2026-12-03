"""Exercise the market ledger without fetching or inventing price data."""
import csv
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fincollect import collector, ledger, market, parsers


URL = "https://example.org/original"


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = ledger.connect(Path(self.temp.name) / "ledger.sqlite3")
        self.today = datetime.now(timezone.utc).date()

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def price(self, asset, when, close, ident=None):
        spec = market.registry()[asset]
        return {"id": ident or f"{asset}-{when}", "asset": asset, "trade_date": str(when),
                "close": close, "currency": spec["currency"], "unit": spec["unit"],
                "quote_type": spec["quote_type"], "observed_at": datetime.now(timezone.utc).isoformat(),
                "source_urls": [URL]}

    def forecast(self, ident, target_date, target_price=110, publication=None, **extra):
        spec = market.registry()["sp500"]
        publication = publication or target_date - timedelta(days=30)
        result = {"id": ident, "family_id": ident, "forecaster_id": "analyst-1",
                  "forecaster_name": "Analyst One", "institution": "Example Research",
                  "claim": "Index target", "published_at": datetime.combine(publication, datetime.min.time(), timezone.utc).isoformat(),
                  "target_date": str(target_date), "asset": "sp500", "direction": "bullish",
                  "target_price": target_price, "currency": spec["currency"], "unit": spec["unit"],
                  "quote_type": spec["quote_type"], "scenario_kind": "base_target", "source_urls": [URL]}
        result.update(extra)
        return result

    def test_prices_are_append_only_and_gold_conversion_is_reproducible(self):
        yesterday = self.today - timedelta(days=1)
        prices = [self.price("xauusd", yesterday, 3000), self.price("usdcny", yesterday, 7.2)]
        ledger.ingest(self.db, {"asset_prices": prices})
        self.assertEqual(market.derive_gold(self.db)["asset_prices"], 1)
        self.assertEqual(market.derive_gold(self.db)["asset_prices"], 0)
        converted = next(p for p in market.latest_prices(self.db) if p["asset"] == "xaucnyg")
        self.assertAlmostEqual(converted["close"], 3000 * 7.2 / market.TROY_OUNCE_GRAMS)
        with self.assertRaises(ValueError):
            ledger.ingest(self.db, {"asset_prices": [self.price("xauusd", yesterday, 3100, "uncited-correction")]})
        revised = self.price("xauusd", yesterday, 3100, "corrected-gold")
        revised["supersedes"] = prices[0]["id"]
        ledger.ingest(self.db, {"asset_prices": [revised]})
        self.assertEqual(len([p for p in ledger.records(self.db, "asset_prices") if p["asset"] == "xauusd"]), 2)
        self.assertEqual(market.derive_gold(self.db)["asset_prices"], 1)
        self.assertAlmostEqual(next(p for p in market.latest_prices(self.db) if p["asset"] == "xaucnyg")["close"],
                               3100 * 7.2 / market.TROY_OUNCE_GRAMS)

    def test_forecast_assessment_waits_for_deadline_and_excludes_scenarios(self):
        tomorrow = self.today + timedelta(days=1)
        yesterday = self.today - timedelta(days=1)
        pending = self.forecast("pending", tomorrow)
        matured = self.forecast("matured", yesterday)
        scenario = self.forecast("scenario", yesterday, scenario_kind="scenario_parameter", scenario_label="bull case")
        ledger.ingest(self.db, {"asset_prices": [self.price("sp500", yesterday, 100)],
                                "asset_forecasts": [pending, matured, scenario]})
        self.assertEqual(market.assess_due(self.db)["assessed"], 1)
        self.assertEqual(market.assess_due(self.db)["assessed"], 0)
        assessment = ledger.records(self.db, "price_assessments")[0]
        self.assertEqual(assessment["forecast_id"], "matured")
        self.assertAlmostEqual(assessment["signed_bias"], .1)
        with self.assertRaises(ValueError):
            ledger.ingest(self.db, {"price_assessments": [dict(assessment, id="early", forecast_id="pending", supersedes=None)]})
        self.assertIsNone(next(x for x in market.adjusted_targets(self.db) if x["forecast_id"] == "pending")["adjusted_target"])

    def test_corrected_price_creates_new_assessment_without_erasing_original(self):
        yesterday = self.today - timedelta(days=1)
        initial = self.price("sp500", yesterday, 100)
        ledger.ingest(self.db, {"asset_prices": [initial],
                                "asset_forecasts": [self.forecast("target", yesterday)]})
        self.assertEqual(market.assess_due(self.db)["assessed"], 1)
        corrected = self.price("sp500", yesterday, 105, "revised-price")
        corrected["supersedes"] = initial["id"]
        ledger.ingest(self.db, {"asset_prices": [corrected]})
        self.assertEqual(market.assess_due(self.db)["assessed"], 1)
        self.assertEqual(len(ledger.records(self.db, "price_assessments")), 2)
        self.assertAlmostEqual(market.forecast_stats(self.db)[0]["mean_signed_bias"], 110 / 105 - 1)

    def test_unadjusted_share_requires_reviewed_split_comparison(self):
        target = self.today - timedelta(days=1)
        spec = market.registry()["nvda"]
        forecast = self.forecast("share-target", target, 1000)
        forecast.update(asset="nvda", currency=spec["currency"], unit=spec["unit"],
                        quote_type=spec["quote_type"])
        price = self.price("nvda", target, 100)
        ledger.ingest(self.db, {"asset_prices": [price], "asset_forecasts": [forecast]})
        outcome = market.assess_due(self.db)
        self.assertEqual(outcome["assessed"], 0)
        self.assertIn("split factor", outcome["skipped"][0]["reason"])
        assessment = {"id": "checked-share", "forecast_id": forecast["id"],
                      "price_id": price["id"], "actual_close": 100, "actual_trade_date": str(target),
                      "assessed_at": datetime.now(timezone.utc).isoformat(), "comparison_factor": 10,
                      "comparable_target": 100, "signed_bias": 0,
                      "absolute_percentage_error": 0, "source_urls": [URL],
                      "comparison_source_urls": ["https://example.org/splits"]}
        ledger.ingest(self.db, {"price_assessments": [assessment]})
        self.assertEqual(market.forecast_stats(self.db)[0]["resolved_sample_size"], 1)
        self.assertEqual(market.forecast_stats(self.db)[0]["mean_signed_bias"], 0)

    def test_five_assessed_samples_enable_auditable_adjustment(self):
        forecasts, prices = [], []
        for n in range(5):
            target = self.today - timedelta(days=50 + n * 40)
            forecasts.append(self.forecast(f"old-{n}", target))
            prices.append(self.price("sp500", target, 100))
        pending = self.forecast("new", self.today + timedelta(days=20), publication=self.today - timedelta(days=10))
        ledger.ingest(self.db, {"asset_prices": prices, "asset_forecasts": forecasts + [pending]})
        self.assertEqual(market.assess_due(self.db)["assessed"], 5)
        row = next(x for x in market.adjusted_targets(self.db) if x["forecast_id"] == "new")
        self.assertEqual(row["resolved_sample_size"], 5)
        self.assertAlmostEqual(row["adjusted_target"], 100)
        self.assertEqual(market.record_adjusted(self.db)["adjusted_targets"], 1)
        self.assertEqual(market.record_adjusted(self.db)["adjusted_targets"], 0)
        self.assertEqual(len(ledger.records(self.db, "adjusted_targets")), 1)

    def test_consensus_keeps_raw_mean_separate_without_verified_history(self):
        target = self.today + timedelta(days=30)
        first = self.forecast("bank-a", target, 8500, institution="Bank A", forecaster_id="a")
        second = self.forecast("bank-b", target, 8700, institution="Bank B", forecaster_id="b")
        ledger.ingest(self.db, {"asset_forecasts": [first, second]})
        row = market.consensus_targets(self.db)[0]
        self.assertEqual(row["raw_equal_weight_mean"], 8600)
        self.assertIsNone(row["own_estimate"])
        self.assertEqual(row["status"], "insufficient_verified_history")

    def test_consensus_counts_one_vote_per_institution(self):
        target = self.today + timedelta(days=30)
        same_bank = [self.forecast("team-one", target, 8000, institution="Bank A", forecaster_id="a1",
                                   publication=self.today - timedelta(days=29)),
                     self.forecast("team-two", target, 9000, institution="Bank A", forecaster_id="a2",
                                   publication=self.today - timedelta(days=20))]
        other_bank = self.forecast("other", target, 8500, institution="Bank B", forecaster_id="b")
        ledger.ingest(self.db, {"asset_forecasts": same_bank + [other_bank]})
        row = market.consensus_targets(self.db)[0]
        self.assertEqual(row["institutions"], 2)
        self.assertEqual(row["raw_equal_weight_mean"], 8750)

    def test_consensus_corrects_bias_and_downweights_larger_errors(self):
        forecasts, prices = [], []
        for n in range(5):
            target = self.today - timedelta(days=50 + n * 40)
            prices.append(self.price("sp500", target, 100))
            forecasts.extend([
                self.forecast(f"a-old-{n}", target, 130, institution="Bank A", forecaster_id="a"),
                self.forecast(f"b-old-{n}", target, 80, institution="Bank B", forecaster_id="b"),
            ])
        long_target = self.today - timedelta(days=310)
        prices.append(self.price("sp500", long_target, 100))
        forecasts.append(self.forecast("a-long-horizon", long_target, 130, institution="Bank A",
                                       forecaster_id="a", publication=long_target - timedelta(days=730)))
        future = self.today + timedelta(days=30)
        forecasts.extend([
            self.forecast("a-new", future, 130, institution="Bank A", forecaster_id="a"),
            self.forecast("b-new", future, 80, institution="Bank B", forecaster_id="b"),
        ])
        ledger.ingest(self.db, {"asset_prices": prices, "asset_forecasts": forecasts})
        self.assertEqual(market.assess_due(self.db)["assessed"], 11)
        row = market.consensus_targets(self.db)[0]
        self.assertEqual(row["status"], "calculated")
        self.assertEqual(row["eligible_institutions"], 2)
        self.assertEqual(row["raw_equal_weight_mean"], 105)
        self.assertAlmostEqual(row["own_estimate"], 100)
        a, b = row["components"]
        self.assertAlmostEqual(a["adjusted_target"], 100)
        self.assertAlmostEqual(b["adjusted_target"], 100)
        self.assertEqual(a["resolved_sample_size"], 5)
        self.assertLess(a["weight"], b["weight"])

    def test_adjustment_counts_one_realised_close_per_target_date(self):
        target = self.today - timedelta(days=50)
        pending = self.forecast("new", self.today + timedelta(days=20),
                                publication=self.today - timedelta(days=10))
        duplicates = [self.forecast(f"old-{n}", target, 110) for n in range(5)]
        ledger.ingest(self.db, {"asset_prices": [self.price("sp500", target, 100)],
                                "asset_forecasts": duplicates + [pending]})
        self.assertEqual(market.assess_due(self.db)["assessed"], 5)
        row = next(r for r in market.adjusted_targets(self.db) if r["forecast_id"] == "new")
        self.assertEqual(row["resolved_sample_size"], 1)
        self.assertIsNone(row["adjusted_target"])
        assessments = ledger.records(self.db, "price_assessments")
        with self.assertRaisesRegex(ValueError, "distinct realised target dates"):
            ledger.ingest(self.db, {"adjusted_targets": [{"id": "invalid-duplicate-evidence", "forecast_id": "new",
                                                         "calculated_at": datetime.now(timezone.utc).isoformat(),
                                                         "adjusted_price": 100, "assessment_ids": [a["id"] for a in assessments],
                                                         "source_urls": [URL]}]})

    def test_as_of_excludes_later_assessments_and_revisions(self):
        target = self.today - timedelta(days=50)
        pending = self.forecast("new", self.today + timedelta(days=20),
                                publication=self.today - timedelta(days=10))
        old = self.forecast("old", target, 110)
        ledger.ingest(self.db, {"asset_prices": [self.price("sp500", target, 100)],
                                "asset_forecasts": [old, pending]})
        before_review = next(r for r in ledger.records(self.db, "asset_forecasts") if r["id"] == "new")["recorded_at"]
        self.assertEqual(market.adjusted_targets(self.db, before_review)[0]["resolved_sample_size"], 0)
        market.assess_due(self.db)
        after_review = ledger.records(self.db, "price_assessments")[0]["recorded_at"]
        self.assertEqual(market.adjusted_targets(self.db, after_review)[0]["resolved_sample_size"], 1)
        corrected = self.price("sp500", target, 120, "corrected-old-close")
        corrected["supersedes"] = f"sp500-{target}"
        ledger.ingest(self.db, {"asset_prices": [corrected]})
        market.assess_due(self.db)
        self.assertAlmostEqual(market.adjusted_targets(self.db, after_review)[0]["mean_signed_bias"], .1)
        self.assertAlmostEqual(market.adjusted_targets(self.db)[0]["mean_signed_bias"], 110 / 120 - 1)
        revision = self.forecast("new-revision", self.today + timedelta(days=20), 120,
                                 publication=self.today - timedelta(days=1), family_id="new", supersedes="new")
        ledger.ingest(self.db, {"asset_forecasts": [revision]})
        self.assertEqual(market.consensus_targets(self.db, after_review)[0]["components"][0]["raw_target"], 110)
        self.assertEqual(market.consensus_targets(self.db)[0]["components"][0]["raw_target"], 120)

    def test_csv_import_deduplicates_and_retains_source(self):
        path = Path(self.temp.name) / "prices.csv"
        row = {"asset": "sp500", "trade_date": str(self.today - timedelta(days=1)), "close": "100",
               "currency": "USD", "unit": "index_points", "quote_type": "official_close", "source_url": URL}
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=row)
            writer.writeheader()
            writer.writerows([row, row])
        self.assertEqual(market.import_price_csv(self.db, path)["asset_prices"], 1)
        self.assertEqual(market.import_price_csv(self.db, path)["asset_prices"], 0)
        self.assertEqual(ledger.records(self.db, "asset_prices")[0]["source_urls"], [URL])

    def test_public_social_posts_reject_reposts_and_other_authors(self):
        source = {"kind": "bsky", "url": "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?actor=federalreserve.gov&filter=posts_no_replies&limit=100",
                  "actor": "federalreserve.gov", "actor_did": "did:plc:trusted", "allowed_hosts": ["bsky.app"]}
        post = {"post": {"author": {"did": "did:plc:trusted", "handle": "federalreserve.gov"},
                         "uri": "at://did:plc:trusted/app.bsky.feed.post/abc123",
                         "record": {"text": "Official public statement about policy", "createdAt": "2026-12-01T12:00:00Z"}}}
        forged = json.loads(json.dumps(post))
        forged["post"]["author"]["did"] = "did:plc:forged"
        result = parsers.parse(json.dumps({"feed": [post, dict(post, reason={"$type": "repost"}), forged]}).encode(), source)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["url"], "https://bsky.app/profile/federalreserve.gov/post/abc123")

    def test_social_config_rejects_actor_mismatch(self):
        source = next(s for s in collector.load_config("config/sources.json") if s["id"] == "fed-bluesky")
        source["actor"] = "unrelated.example"
        path = Path(self.temp.name) / "sources.json"
        path.write_text(json.dumps({"sources": [source]}), encoding="utf-8")
        with self.assertRaises(ValueError):
            collector.load_config(path)


if __name__ == "__main__":
    unittest.main()

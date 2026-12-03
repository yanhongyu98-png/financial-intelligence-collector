"""Public reference prices must retain dates, quotes and source failures."""
import json
import tempfile
import unittest
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from fincollect import ledger, reference_prices


class FakeClient:
    def __init__(self, responses):
        self.responses = responses

    def get(self, url):
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(body=value)


class ReferencePriceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = ledger.connect(Path(self.temp.name) / "research.sqlite3")
        self.now = datetime.now(timezone.utc)
        self.prior_day = self.now.date() - timedelta(days=1)
        gold_time = datetime.combine(self.prior_day, time(23), timezone.utc)
        self.gold = json.dumps({"symbol": "XAU", "currency": "USD", "price": 3740.5,
                                "updatedAt": gold_time.isoformat()}).encode()
        self.ecb = (f"<Envelope><Cube><Cube time='{self.prior_day}'>"
                    "<Cube currency='USD' rate='1.08'/><Cube currency='CNY' rate='7.20'/>"
                    "</Cube></Cube></Envelope>").encode()

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def test_fetch_records_dated_sources_once_and_derives_gold(self):
        client = FakeClient({reference_prices.GOLD_URL: self.gold, reference_prices.ECB_URL: self.ecb})
        first = reference_prices.fetch_reference_prices(self.db, client=client, observed_at=self.now)
        self.assertEqual(first["status"], "partial")
        self.assertEqual(first["configured_sources_status"], "complete")
        self.assertEqual(first["derived_gold_records"], 1)
        prices = ledger.records(self.db, "asset_prices")
        self.assertEqual({p["asset"] for p in prices}, {"xauusd", "usdcny", "xaucnyg"})
        self.assertAlmostEqual(next(p["close"] for p in prices if p["asset"] == "usdcny"), 7.2 / 1.08)
        self.assertTrue(all(p["trade_date"] == str(self.prior_day) for p in prices))
        again = reference_prices.fetch_reference_prices(self.db, client=client, observed_at=self.now)
        self.assertEqual(again["status"], "partial")
        self.assertEqual(again["derived_gold_records"], 0)
        self.assertEqual(len(ledger.records(self.db, "asset_prices")), 3)

    def test_source_failure_and_same_day_change_do_not_overwrite(self):
        good = FakeClient({reference_prices.GOLD_URL: self.gold, reference_prices.ECB_URL: OSError("source unavailable")})
        result = reference_prices.fetch_reference_prices(self.db, client=good, observed_at=self.now)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(ledger.records(self.db, "asset_prices")), 1)
        revised = json.loads(self.gold)
        revised["price"] = 3800
        changed = FakeClient({reference_prices.GOLD_URL: json.dumps(revised).encode(), reference_prices.ECB_URL: self.ecb})
        result = reference_prices.fetch_reference_prices(self.db, client=changed, observed_at=self.now)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["sources"][0]["status"], "already_recorded")
        self.assertEqual(next(p["close"] for p in ledger.records(self.db, "asset_prices") if p["asset"] == "xauusd"), 3740.5)
        revised_ecb = self.ecb.replace(b"7.20", b"7.25")
        changed.responses[reference_prices.ECB_URL] = revised_ecb
        result = reference_prices.fetch_reference_prices(self.db, client=changed, observed_at=self.now)
        self.assertEqual(result["sources"][1]["status"], "same_day_change_needs_review")
        self.assertAlmostEqual(next(p["close"] for p in ledger.records(self.db, "asset_prices") if p["asset"] == "usdcny"), 7.2 / 1.08)

    def test_rejects_stale_or_wrong_asset_without_inventing_today_price(self):
        stale = json.dumps({"symbol": "XAU", "currency": "USD", "price": 3740.5,
                            "updatedAt": (self.now - timedelta(days=4)).isoformat()}).encode()
        client = FakeClient({reference_prices.GOLD_URL: stale, reference_prices.ECB_URL: b"<Envelope/>"})
        result = reference_prices.fetch_reference_prices(self.db, client=client, observed_at=self.now)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(ledger.records(self.db, "asset_prices"), [])


if __name__ == "__main__":
    unittest.main()

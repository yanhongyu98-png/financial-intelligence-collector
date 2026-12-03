"""Public reference prices must retain dates, quotes and source failures."""
import json
import tempfile
import unittest
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from fincollect import ledger, reference_prices


class FakeClient:
    def __init__(self, responses):
        self.responses = responses

    def get(self, url):
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(body=value)


class ProviderClient(FakeClient):
    def __init__(self, gold, ecb, trade_date, *, bad_symbol=None):
        super().__init__({reference_prices.GOLD_URL: gold, reference_prices.ECB_URL: ecb})
        self.trade_date = str(trade_date)
        self.bad_symbol = bad_symbol

    def get(self, url):
        if url in self.responses:
            return super().get(url)
        query = parse_qs(urlsplit(url).query)
        if urlsplit(url).hostname == "api.stlouisfed.org":
            self._check_key(query, "api_key", "fred-secret")
            return SimpleNamespace(body=json.dumps({"observations": [
                {"date": self.trade_date, "value": "8250.12"},
                {"date": "2020-01-01", "value": "."}]}).encode())
        self._check_key(query, "apikey", "alpha-secret")
        symbol = query["symbol"][0]
        if symbol == self.bad_symbol:
            raise OSError(f"request to {url} failed")
        return SimpleNamespace(body=json.dumps({"Meta Data": {"2. Symbol": symbol},
            "Time Series (Daily)": {self.trade_date: {"4. close": "205.75"}}}).encode())

    @staticmethod
    def _check_key(query, field, expected):
        if query.get(field) != [expected]:
            raise AssertionError("Missing test key")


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

    def test_optional_key_providers_fill_daily_indices_and_equities(self):
        client = ProviderClient(self.gold, self.ecb, self.prior_day)
        result = reference_prices.fetch_reference_prices(
            self.db, client=client, observed_at=self.now,
            fred_key="fred-secret", alpha_key="alpha-secret")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["uncovered_assets"], [])
        prices = ledger.records(self.db, "asset_prices")
        self.assertEqual(len(prices), 15)
        self.assertEqual(next(p["close"] for p in prices if p["asset"] == "sp500"), 8250.12)
        self.assertEqual(next(p["close"] for p in prices if p["asset"] == "nvda"), 205.75)
        self.assertFalse(any("secret" in json.dumps(p) for p in prices))
        self.assertFalse("secret" in json.dumps(result))
        again = reference_prices.fetch_reference_prices(
            self.db, client=client, observed_at=self.now,
            fred_key="fred-secret", alpha_key="alpha-secret")
        self.assertEqual(again["status"], "complete")
        self.assertEqual(len(ledger.records(self.db, "asset_prices")), 15)

    def test_provider_failure_is_partial_and_never_leaks_key(self):
        client = ProviderClient(self.gold, self.ecb, self.prior_day, bad_symbol="NVDA")
        result = reference_prices.fetch_reference_prices(
            self.db, client=client, observed_at=self.now,
            fred_key="fred-secret", alpha_key="alpha-secret")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["uncovered_assets"], ["nvda"])
        self.assertEqual(next(r for r in result["sources"] if r["asset"] == "nvda")["error"], "OSError")
        self.assertFalse("secret" in json.dumps(result))

    def test_provider_rejects_stale_and_wrong_symbol(self):
        old_date = self.now.date() - timedelta(days=7)
        old = json.dumps({"observations": [{"date": str(old_date), "value": "8000"}]}).encode()
        with self.assertRaises(ValueError):
            reference_prices.fred_close(old, self.now, "sp500")
        wrong = json.dumps({"Meta Data": {"2. Symbol": "MSFT"},
                            "Time Series (Daily)": {str(self.prior_day): {"4. close": "100"}}}).encode()
        with self.assertRaises(ValueError):
            reference_prices.alpha_close(wrong, self.now, "nvda")


if __name__ == "__main__":
    unittest.main()

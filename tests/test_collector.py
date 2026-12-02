import html
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fincollect import store
from fincollect.collector import collect, export_report, locked, load_config
from fincollect.http import Client, FetchError, Response, RobotsDenied
from fincollect.parsers import parse, canonical_url, article_metadata, parsed_date


SOURCE = {"id": "sample", "name": "Sample", "category": "test", "kind": "feed", "url": "https://example.org/feed"}


def feed(title="First article", extra=""):
    return f'<rss><channel><item><title>{title}</title><link>https://example.org/articles/one?utm_source=test</link><pubDate>Mon, 01 Jun 2026 09:00:00 GMT</pubDate></item>{extra}</channel></rss>'.encode()


class FakeClient:
    def __init__(self, response):
        self.response, self.requests = response, []

    def get(self, url, headers=None):
        self.requests.append((url, headers))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class ParserTests(unittest.TestCase):
    def test_federal_register_indexes_only_sec_documents(self):
        source = next(s for s in load_config("config/sources.json") if s["id"] == "sec-federal-register")
        good = {"title": "SEC final rule", "html_url": "https://www.federalregister.gov/documents/2026/12/02/example",
                "publication_date": "2026-12-02", "type": "Rule", "abstract": "A test abstract.",
                "document_number": "2026-12345", "agencies": [{"id": 466}]}
        records = [good, dict(good, agencies=[{"id": 1}], html_url="https://www.federalregister.gov/documents/other"),
                   dict(good, agencies=None), dict(good, html_url="https://example.org/documents/foreign")]
        items = parse(json.dumps({"results": records}).encode(), source)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["published_at"], "2026-12-02")
        self.assertEqual(items[0]["document_number"], "2026-12345")
        with self.assertRaisesRegex(ValueError, "results array"):
            parse(b'{}', source)

    def test_federal_register_rejects_unbounded_endpoint(self):
        source = next(s for s in load_config("config/sources.json") if s["id"] == "sec-federal-register")
        source["url"] = source["url"].replace("per_page=100", "per_page=1000")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sources.json"
            path.write_text(json.dumps({"sources": [source]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "bounded SEC agency API"):
                load_config(path)

    def test_rss_dates_and_tracking(self):
        items = parse(feed(), SOURCE)
        self.assertEqual(items[0]["url"], "https://example.org/articles/one")
        self.assertEqual(items[0]["published_at"], "2026-06-01T09:00:00+00:00")

    def test_atom(self):
        body = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Atom title</title><link rel="self" href="/not-this"/><link rel="alternate" href="/article"/><updated>2026-01-01T10:00:00Z</updated></entry></feed>'
        item = parse(body, SOURCE)[0]
        self.assertEqual(item["url"], "https://example.org/article")
        self.assertIsNone(item["published_at"])
        self.assertIsNotNone(item["modified_at"])

    def test_sitemap_is_not_publication(self):
        source = dict(SOURCE, kind="sitemap", include_url="/article/")
        body = b'<urlset><url><loc>https://example.org/article/new-research</loc><lastmod>2026-01-10</lastmod></url><url><loc>https://example.org/login</loc></url></urlset>'
        item = parse(body, source)[0]
        self.assertEqual(item["title_source"], "url_slug")
        self.assertEqual(item["modified_at"], "2026-01-10")
        self.assertIsNone(item["published_at"])

    def test_reject_xml_entities_and_index(self):
        for body in (b'<!DOCTYPE foo [<!ENTITY x "bad">]><rss/>', b'<sitemapindex/>', b'<html/>'):
            with self.assertRaises(ValueError):
                parse(body, SOURCE)

    def test_oaktree_embedded_json(self):
        source = dict(SOURCE, kind="oaktree", include_url="/insights/memo/")
        data = [{"Title": "Research memo title", "MoreLink": "/insights/memo/test", "IsoDate": "2026-01-05T08:00:00.0000000Z"},
                {"Title": "Research memo audio", "MoreLink": "/insights/memo-podcast/test"}]
        body = ('<div data-items="' + html.escape(json.dumps(data), quote=True) + '"></div>').encode()
        items = parse(body + body, source)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Research memo title")

    def test_html_ignores_menu_and_unsafe_links(self):
        source = dict(SOURCE, kind="html", include_url="/article/", link_class="headline")
        body = b'<a href="/article/x">Menu item</a><a class="headline" href="javascript:alert(1)">Unsafe link</a><a class="headline" href="https://elsewhere.org/article/x">Other host</a><a class="headline" href="/article/a"><b>Real research title</b></a>'
        items = parse(body, source)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Real research title")

    def test_metadata_no_script_and_no_invented_timezone(self):
        metadata = article_metadata(b'<title>Fallback title</title><meta property="og:title" content="Publisher title"><meta name="description" content="Some facts"><script>bad()</script>')
        self.assertEqual(metadata["title"], "Publisher title")
        self.assertIsNone(metadata["published_at"])
        self.assertIsNone(parsed_date("2026-01-01T10:00:00"))
        self.assertIsNone(parsed_date("2026-99-99"))

    def test_url_identity_keeps_meaningful_query(self):
        self.assertEqual(canonical_url("https://EXAMPLE.org:443/a?b=2&utm_source=x&a=1#here"), "https://example.org/a?a=1&b=2")
        self.assertNotEqual(canonical_url("https://example.org/a?id=1"), canonical_url("https://example.org/a?id=2"))
        for url in ("file:///secret", "https://user:pass@example.org/"):
            with self.assertRaises(ValueError):
                canonical_url(url)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "test.db"
        self.db = store.connect(self.path)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def run_feed(self, body=None, status=200):
        client = FakeClient(Response(status, feed() if body is None else body, {"etag": "v1"}, SOURCE["url"]))
        return collect(self.db, [SOURCE], client), client

    def test_baseline_idempotency_and_revision(self):
        first, _ = self.run_feed()
        second, _ = self.run_feed()
        third, _ = self.run_feed(feed("Revised research title"))
        self.assertEqual(first["counts"]["baseline"], 1)
        self.assertEqual(second["items"], [])
        self.assertEqual(third["counts"]["updated"], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM item_versions").fetchone()[0], 2)

    def test_new_after_baseline(self):
        self.run_feed()
        extra = '<item><title>Second article</title><link>https://example.org/articles/two</link></item>'
        report, _ = self.run_feed(feed(extra=extra))
        self.assertEqual(report["counts"]["new"], 1)

    def test_conditional_fetch(self):
        self.run_feed()
        report, client = self.run_feed(b"", 304)
        self.assertEqual(client.requests[0][1]["If-None-Match"], "v1")
        self.assertEqual(report["sources"][0]["status"], "not_modified")

    def test_empty_does_not_advance_state(self):
        report, _ = self.run_feed(b'<rss><channel/></rss>')
        self.assertEqual(report["sources"][0]["status"], "empty")
        self.assertIsNone(store.state(self.db, SOURCE))

    def test_config_change_resets_validators(self):
        self.run_feed()
        changed = dict(SOURCE, include_url="/articles/")
        self.assertIsNone(store.state(self.db, changed))

    def test_failure_is_not_no_news(self):
        report = collect(self.db, [SOURCE], FakeClient(RobotsDenied("Denied")))
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["sources"][0]["status"], "robots_denied")

    def test_export_roundtrip_and_event_cursor(self):
        report, _ = self.run_feed()
        out = Path(self.temp.name) / "out"
        export_report(report, out)
        self.assertEqual(json.loads((out / "report.json").read_text("utf-8")), report)
        self.assertEqual(store.latest_run(self.db), report)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM discovery_events").fetchone()[0], 1)
        self.assertEqual(json.loads((out / "items.jsonl").read_text("utf-8"))["change"], "baseline")

    def test_os_lock(self):
        with locked(self.path):
            with self.assertRaises(RuntimeError):
                with locked(self.path):
                    pass


class NetworkBoundaryTests(unittest.TestCase):
    def test_private_addresses_rejected_before_request(self):
        result = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        with patch("socket.getaddrinfo", return_value=result):
            with self.assertRaises(FetchError):
                Client().get("https://example.org/private")

    def test_robots_error_fails_closed(self):
        client = Client()
        with patch.object(client, "_validate", side_effect=lambda u: u), patch.object(client, "_raw", return_value=Response(503, b"", {}, "https://example.org/robots.txt")):
            with self.assertRaises(FetchError):
                client.get("https://example.org/article")

    def test_robots_disallow(self):
        client = Client()
        response = Response(200, b'User-agent: *\nDisallow: /private', {}, "https://example.org/robots.txt")
        with patch.object(client, "_validate", side_effect=lambda u: u), patch.object(client, "_raw", return_value=response):
            with self.assertRaises(RobotsDenied):
                client.get("https://example.org/private")


if __name__ == "__main__":
    unittest.main()

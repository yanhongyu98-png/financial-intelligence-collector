"""Exercise real stdlib HTTP framing with deterministic in-memory sockets."""
import http.client
import io
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

from fincollect import store
from fincollect.collector import collect
from fincollect.http import Client, FetchError


URL = "https://example.org/feed"


class FragmentedBuffer(io.BytesIO):
    """A transport wrapper that returns less than the requested read size."""

    def read(self, size=-1):
        return super().read(min(size, 8192) if size >= 0 else 8192)

    def read1(self, size=-1):
        return self.read(size)


class WireSocket:
    def __init__(self, wire, fragmented=False):
        self.buffer = FragmentedBuffer(wire) if fragmented else io.BytesIO(wire)

    def makefile(self, *args):
        return self.buffer


def response(body=b"complete", headers=None, status=200, fragmented=False):
    headers = {"Content-Length": str(len(body))} if headers is None else headers
    wire = f"HTTP/1.1 {status} Test\r\n".encode()
    wire += b"".join(f"{k}: {v}\r\n".encode() for k, v in headers.items())
    result = http.client.HTTPResponse(WireSocket(wire + b"\r\n" + body, fragmented))
    result.begin()
    result.code = result.status
    return result


class BodyRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.client = Client(delay=0, retries=1)
        self.client.opener = Mock()
        self.validate = patch.object(self.client, "_validate", side_effect=lambda u: u)
        self.validate.start()
        self.addCleanup(self.validate.stop)
        self.sleep = patch("fincollect.http.time.sleep")
        self.sleep.start()
        self.addCleanup(self.sleep.stop)

    def test_fragmented_large_http_chunk_is_read_completely(self):
        payload = b"article content " * 65000
        wire = f"{len(payload):X}\r\n".encode() + payload + b"\r\n0\r\n\r\n"
        headers = {"Transfer-Encoding": "chunked"}
        # Reproduce the old one-shot read failing on the same complete payload.
        with response(wire, headers, fragmented=True) as old:
            with self.assertRaises(http.client.IncompleteRead):
                old.read(5_000_001)
        self.client.opener.open.return_value = response(wire, headers, fragmented=True)
        self.assertEqual(self.client._raw(URL).body, payload)
        self.assertEqual(self.client.opener.open.call_count, 1)

    def test_chunked_disconnect_restarts_get_without_appending_partial_body(self):
        broken = response(b"10\r\npartial", {"Transfer-Encoding": "chunked"})
        good = response(b"8\r\ncomplete\r\n0\r\n\r\n", {"Transfer-Encoding": "chunked"})
        self.client.opener.open.side_effect = [broken, good]
        result = self.client._raw(URL, {"If-None-Match": '"v1"'})
        self.assertEqual(result.body, b"complete")
        self.assertTrue(broken.isclosed())
        self.assertTrue(good.isclosed())
        requests = [call.args[0] for call in self.client.opener.open.call_args_list]
        self.assertEqual([req.full_url for req in requests], [URL, URL])
        self.assertEqual([req.get_header("If-none-match") for req in requests], ['"v1"', '"v1"'])

    def test_missing_final_chunk_is_not_success(self):
        self.client.retries = 0
        self.client.opener.open.return_value = response(b"8\r\ncomplete\r\n", {"Transfer-Encoding": "chunked"})
        with self.assertRaisesRegex(FetchError, "IncompleteRead"):
            self.client._raw(URL)

    def test_short_content_length_body_is_retried(self):
        self.client.opener.open.side_effect = [response(b"short", {"Content-Length": "20"}), response()]
        self.assertEqual(self.client._raw(URL).body, b"complete")
        self.assertEqual(self.client.opener.open.call_count, 2)

    def test_read_timeout_and_connection_reset_are_retried(self):
        for error in (TimeoutError(), ConnectionResetError()):
            with self.subTest(error=type(error).__name__):
                broken = response()
                broken.read1 = Mock(side_effect=error)
                self.client.opener.open.reset_mock()
                self.client.opener.open.side_effect = [broken, response()]
                self.assertEqual(self.client._raw(URL).body, b"complete")
                self.assertTrue(broken.isclosed())
                self.assertEqual(self.client.opener.open.call_count, 2)

    def test_incomplete_body_exhausts_only_configured_retry_budget(self):
        self.client.opener.open.side_effect = [response(b"bad", {"Content-Length": "20"}) for _ in range(2)]
        with self.assertRaisesRegex(FetchError, "Transport failed: IncompleteRead"):
            self.client._raw(URL)
        self.assertEqual(self.client.opener.open.call_count, 2)

    def test_byte_limit_with_or_without_length_and_chunking(self):
        self.client.max_bytes = 8
        cases = [(b"123456789", {"Content-Length": "9"}),
                 (b"123456789", {}),
                 (b"9\r\n123456789\r\n0\r\n\r\n", {"Transfer-Encoding": "chunked"})]
        for body, headers in cases:
            with self.subTest(headers=headers):
                self.client.opener.open.reset_mock()
                self.client.opener.open.return_value = response(body, headers)
                with self.assertRaisesRegex(FetchError, "byte limit"):
                    self.client._raw(URL)
                self.assertEqual(self.client.opener.open.call_count, 1)

    def test_exact_limit_and_close_delimited_body(self):
        self.client.max_bytes = 8
        self.client.opener.open.return_value = response(b"complete", {})
        self.assertEqual(self.client._raw(URL).body, b"complete")

    def test_not_modified_content_length_does_not_require_body(self):
        self.client.opener.open.return_value = response(b"", {"Content-Length": "9999999"}, 304)
        result = self.client._raw(URL)
        self.assertEqual((result.status, result.body), (304, b""))

    def test_invalid_content_length_fails_without_retry(self):
        for value in ("-1", "garbage", "5, 5"):
            with self.subTest(value=value):
                self.client.opener.open.reset_mock()
                self.client.opener.open.return_value = response(b"hello", {"Content-Length": value})
                with self.assertRaisesRegex(FetchError, "Invalid Content-Length"):
                    self.client._raw(URL)
                self.assertEqual(self.client.opener.open.call_count, 1)

    def test_http_error_response_still_supports_body_reading(self):
        underlying = response(b"absent", status=404)
        error = urllib.error.HTTPError(URL, 404, "Not Found", underlying.headers, underlying)
        self.client.opener.open.side_effect = error
        result = self.client._raw(URL, robots_request=True)
        self.assertEqual((result.status, result.body), (404, b"absent"))

    def test_robots_truncation_does_not_cache_partial_policy(self):
        policy = b"User-agent: *\nAllow: /\n"
        self.client.opener.open.side_effect = [response(policy, {"Content-Length": "500"}) for _ in range(2)]
        with self.assertRaisesRegex(FetchError, "IncompleteRead"):
            self.client.get(URL)
        self.assertEqual(self.client.robots, {})
        self.assertTrue(all(c.args[0].full_url.endswith("/robots.txt") for c in self.client.opener.open.call_args_list))

    def test_truncated_feed_does_not_persist_items_or_validators(self):
        body = b"<rss><channel><item><title>Valid prefix</title><link>https://example.org/a</link></item></channel></rss>"
        self.client.opener.open.side_effect = [response(body, {"Content-Length": "500", "ETag": '"bad"'}) for _ in range(2)]
        source = {"id": "sample", "name": "Sample", "category": "test", "kind": "feed", "url": URL}
        with tempfile.TemporaryDirectory() as temp, patch.object(self.client, "_allow"):
            db = store.connect(Path(temp) / "collector.sqlite3")
            try:
                report = collect(db, [source], self.client)
                self.assertEqual(report["status"], "failed")
                self.assertEqual(report["items"], [])
                self.assertIsNone(store.state(db, source))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM discovery_events").fetchone()[0], 0)
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()

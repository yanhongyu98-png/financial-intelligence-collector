"""Exercise real stdlib HTTP framing with deterministic in-memory sockets."""
import gzip
import hashlib
import http.client
import io
import json
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import Mock, patch

from fincollect import store
from fincollect.collector import collect
from fincollect.http import Client, FetchError, MISSING_INTERMEDIATE


URL = "https://example.org/feed"


class CertificateChainTests(unittest.TestCase):
    def test_bundled_public_intermediate_has_expected_fingerprint(self):
        pem = MISSING_INTERMEDIATE.read_text(encoding="ascii")
        der = ssl.PEM_cert_to_DER_cert(pem)
        self.assertEqual(hashlib.sha256(der).hexdigest(),
                         "4102bb08b7ea19e567eb6710384c540afdad993af0d9dfbf91ca6273755b8ba0")

    def test_client_keeps_peer_and_hostname_verification(self):
        client = Client()
        context = next(handler._context for handler in client.opener.handlers
                       if isinstance(handler, urllib.request.HTTPSHandler))
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)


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

    def test_gzip_is_negotiated_and_decoded_using_wire_content_length(self):
        payload = b"research content " * 2000
        wire = gzip.compress(payload)
        self.client.opener.open.return_value = response(wire, {"Content-Length": str(len(wire)), "Content-Encoding": "GZip"})
        result = self.client._raw(URL)
        self.assertEqual(result.body, payload)
        self.assertEqual(result.headers["content-length"], str(len(wire)))
        self.assertEqual(self.client.opener.open.call_args.args[0].get_header("Accept-encoding"), "gzip")

    def test_truncated_gzip_retries_even_if_http_framing_is_complete(self):
        wire = gzip.compress(b"complete")
        self.client.opener.open.side_effect = [
            response(wire[:-4], {"Content-Encoding": "gzip", "Content-Length": str(len(wire) - 4)}),
            response(wire, {"Content-Encoding": "gzip", "Content-Length": str(len(wire))})]
        self.assertEqual(self.client._raw(URL).body, b"complete")
        self.assertEqual(self.client.opener.open.call_count, 2)

    def test_gzip_checksum_truncation_and_deflate_errors_exhaust_retry_budget(self):
        valid = gzip.compress(b"complete")
        invalid_crc = valid[:-8] + bytes([valid[-8] ^ 255]) + valid[-7:]
        invalid_deflate = valid[:10] + b"\x07\0\0\0\0\0\0\0\0"
        for wire in (valid[:-1], invalid_crc, invalid_deflate, b""):
            with self.subTest(wire=wire):
                self.client.opener.open.reset_mock()
                self.client.opener.open.side_effect = [response(wire, {"Content-Encoding": "gzip"}) for _ in range(2)]
                with self.assertRaisesRegex(FetchError, "Transport failed"):
                    self.client._raw(URL)
                self.assertEqual(self.client.opener.open.call_count, 2)

    def test_gzip_decoded_limit_is_enforced_before_full_expansion(self):
        self.client.max_bytes = 1000
        wire = gzip.compress(b"x" * 100_000)
        self.assertLess(len(wire), self.client.max_bytes)
        self.client.opener.open.return_value = response(wire, {"Content-Encoding": "gzip"})
        with self.assertRaisesRegex(FetchError, "Decoded response exceeds"):
            self.client._raw(URL)
        self.assertEqual(self.client.opener.open.call_count, 1)

    def test_gzip_compressed_bytes_are_also_bounded(self):
        self.client.max_bytes = 8
        wire = gzip.compress(b"tiny")
        self.client.opener.open.return_value = response(wire, {"Content-Encoding": "gzip"})
        with self.assertRaisesRegex(FetchError, "Response exceeds"):
            self.client._raw(URL)
        self.assertEqual(self.client.opener.open.call_count, 1)

    def test_exact_decoded_limit_still_validates_gzip_trailer(self):
        self.client.max_bytes = 1000
        wire = gzip.compress(b"x" * 1000)
        self.client.opener.open.return_value = response(wire, {"Content-Encoding": "gzip"})
        self.assertEqual(self.client._raw(URL).body, b"x" * 1000)
        self.client.opener.open.side_effect = [response(wire[:-1], {"Content-Encoding": "gzip"}) for _ in range(2)]
        with self.assertRaisesRegex(FetchError, "EOFError"):
            self.client._raw(URL)

    def test_concatenated_gzip_members_share_limit_and_are_all_validated(self):
        self.client.max_bytes = 1000
        wire = gzip.compress(b"a" * 500) + gzip.compress(b"b" * 500)
        self.client.opener.open.return_value = response(wire, {"Content-Encoding": "gzip"})
        self.assertEqual(self.client._raw(URL).body, b"a" * 500 + b"b" * 500)
        self.client.opener.open.return_value = response(wire + gzip.compress(b"c"), {"Content-Encoding": "gzip"})
        with self.assertRaisesRegex(FetchError, "Decoded response exceeds"):
            self.client._raw(URL)

    def test_bodyless_gzip_304_is_not_decompressed(self):
        self.client.opener.open.return_value = response(b"", {"Content-Encoding": "gzip", "Content-Length": "99999"}, 304)
        self.assertEqual(self.client._raw(URL).body, b"")

    def test_unsupported_content_encoding_is_rejected(self):
        for encoding in ("br", "gzip, br", "deflate"):
            with self.subTest(encoding=encoding):
                self.client.opener.open.return_value = response(b"opaque", {"Content-Encoding": encoding})
                with self.assertRaisesRegex(FetchError, "Unsupported Content-Encoding"):
                    self.client._raw(URL)

    def test_invalid_gzip_cannot_cache_robots_or_import_a_valid_prefix(self):
        wire = gzip.compress(b"User-agent: *\nAllow: /\n")[:-4]
        self.client.opener.open.side_effect = [response(wire, {"Content-Encoding": "gzip"}) for _ in range(2)]
        with self.assertRaises(FetchError):
            self.client.get(URL)
        self.assertEqual(self.client.robots, {})
        body = b"<rss><channel><item><title>Research</title><link>https://example.org/a</link></item></channel></rss>"
        wire = gzip.compress(body)[:-4]
        self.client.opener.open.side_effect = [response(wire, {"Content-Encoding": "gzip", "ETag": '"bad"'}) for _ in range(2)]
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


def dns(*addresses):
    return [(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))
            for address in addresses]


class FakeIPTests(unittest.TestCase):
    def test_fake_dns_is_rejected_by_default_with_actionable_address(self):
        client = Client()
        with patch("socket.getaddrinfo", return_value=dns("198.18.48.208")), patch.object(client.opener, "open") as opened:
            with self.assertRaisesRegex(FetchError, r"example.org -> 198.18.48.208"):
                client.get(URL)
            opened.assert_not_called()

    def test_explicit_pool_allows_https_hostname_and_public_answers(self):
        client = Client(fake_ip_cidrs=["198.18.48.0/24", "198.19.0.0/24"])
        with patch("socket.getaddrinfo", return_value=dns("198.18.48.208", "198.19.0.1", "8.8.8.8", "2606:4700:4700::1111")):
            self.assertEqual(client._validate(URL), URL)

    def test_pool_scope_other_private_and_mixed_answers_still_blocked(self):
        client = Client(fake_ip_cidrs=["198.18.48.0/24"])
        for address in ("198.18.49.1", "127.0.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254", "224.0.0.1", "::1", "fe80::1", "fc00::1", "::ffff:198.18.48.208"):
            with self.subTest(address=address), patch("socket.getaddrinfo", return_value=dns("198.18.48.208", address)):
                with self.assertRaises(FetchError):
                    client._validate(URL)

    def test_fake_pool_never_enables_literal_ips_or_plain_http(self):
        client = Client(fake_ip_cidrs=["198.18.0.0/15"])
        for url in ("https://198.18.48.208/feed", "http://example.org/feed"):
            with self.subTest(url=url), patch("socket.getaddrinfo", return_value=dns("198.18.48.208")):
                with self.assertRaises(FetchError):
                    client._validate(url)

    def test_reject_unrelated_overbroad_or_malformed_cidrs(self):
        for cidr in ("0.0.0.0/0", "198.16.0.0/14", "10.0.0.0/8", "127.0.0.0/8", "::/0", "fd00::/8", "invalid", "198.18.48.1/24"):
            with self.subTest(cidr=cidr):
                with self.assertRaises(ValueError):
                    Client(fake_ip_cidrs=[cidr])

    def test_fake_ip_does_not_bypass_robots_or_redirect_policy(self):
        client = Client(delay=0, fake_ip_cidrs=["198.18.0.0/15"])
        client.opener = Mock()
        with patch("socket.getaddrinfo", return_value=dns("198.18.48.208")), patch("fincollect.http.time.sleep"):
            client.opener.open.return_value = response(b"User-agent: *\nDisallow: /\n")
            with self.assertRaisesRegex(FetchError, "disallowed by robots"):
                client.get(URL)
            self.assertEqual(client.opener.open.call_count, 1)
            for target in ("https://other.example.org/feed", "http://example.org/feed"):
                with self.subTest(target=target):
                    client.opener.open.return_value = response(b"", {"Location": target}, 302)
                    with self.assertRaisesRegex(FetchError, "Cross-host or insecure redirect"):
                        client._raw(URL)

    def test_fake_ip_keeps_tls_verification_and_custom_ca(self):
        context = ssl.create_default_context()
        with patch("fincollect.http.ssl.create_default_context", return_value=context) as factory:
            client = Client(ca_file="trusted.pem", fake_ip_cidrs=["198.18.0.0/15"])
            factory.assert_called_once_with(cafile="trusted.pem")
            handler = next(h for h in client.opener.handlers if isinstance(h, urllib.request.HTTPSHandler))
            self.assertIs(handler._context, context)
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_cli_passes_repeated_cidrs_and_rejects_invalid_before_creating_db(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            database = path / "state.sqlite3"
            config = path / "sources.json"
            source = {"id": "sample", "name": "Sample", "category": "test", "kind": "feed", "url": URL}
            config.write_text(json.dumps({"sources": [source]}), encoding="utf-8")
            args = ["--db", str(database), "--config", str(config), "collect", "--out", str(path / "report")]
            invalid = subprocess.run([sys.executable, "-m", "fincollect", *args, "--fake-ip-cidr", "0.0.0.0/0"], capture_output=True, text=True)
            self.assertEqual(invalid.returncode, 1, invalid.stderr)
            self.assertIn("198.18.0.0/15", invalid.stderr)
            self.assertFalse(database.exists())
            script = '''
import sys
from unittest.mock import patch
from fincollect.cli import main
from fincollect.http import Response
class Client:
    def __init__(self, *args, **kwargs):
        assert kwargs["fake_ip_cidrs"] == ["198.18.48.0/24", "198.19.0.0/24"]
    def get(self, url, headers=None):
        return Response(200, b'<rss><channel><item><title>Research</title><link>https://example.org/a</link></item></channel></rss>', {}, url)
with patch("fincollect.cli.Client", Client):
    sys.exit(main())
'''
            valid = subprocess.run([sys.executable, "-c", script, *args, "--fake-ip-cidr", "198.18.48.0/24", "--fake-ip-cidr", "198.19.0.0/24"], capture_output=True, text=True)
            self.assertEqual(valid.returncode, 0, valid.stderr)
            self.assertEqual(json.loads(valid.stdout)["status"], "complete")


if __name__ == "__main__":
    unittest.main()

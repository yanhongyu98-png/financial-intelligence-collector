"""Bounded GET-only HTTP, conditional requests, robots, pacing, TLS verification."""
import http.client
import ipaddress
import socket
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from .parsers import canonical_url

USER_AGENT = "FinancialIntelligenceCollector/0.1 (public research metadata; no account access)"


class FetchError(RuntimeError):
    pass


class RobotsDenied(FetchError):
    pass


@dataclass
class Response:
    status: int
    body: bytes
    headers: dict
    url: str


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, timeout=20, delay=1.0, max_bytes=5_000_000, retries=1, ca_file=None):
        self.timeout, self.delay, self.max_bytes, self.retries = timeout, delay, max_bytes, retries
        self.last, self.robots, self.crawl_delays = {}, {}, {}
        self.opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)))

    def _validate(self, url):
        url = canonical_url(url)
        p = urlsplit(url)
        addresses = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80), type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            raise FetchError("Private, loopback or non-public addresses are not allowed")
        return url

    def _read_body(self, response, status, headers):
        # A 304 may advertise the full representation's length but has no body.
        if status in (204, 304) or 100 <= status < 200:
            return b""
        expected = None
        if "content-length" in headers and not response.chunked:
            value = headers["content-length"]
            if not value.isascii() or not value.isdigit():
                raise FetchError("Invalid Content-Length")
            expected = int(value)
            if expected > self.max_bytes:
                raise FetchError("Response exceeds configured byte limit")
        body = bytearray()
        while True:
            # read1 tolerates short underlying reads without assuming the entire
            # HTTP chunk arrives at once. Still consume to EOF / final chunk.
            chunk = response.read1(min(64 * 1024, self.max_bytes + 1 - len(body)))
            if not chunk:
                break
            if len(body) + len(chunk) > self.max_bytes:
                raise FetchError("Response exceeds configured byte limit")
            body.extend(chunk)
        if expected is not None and len(body) != expected:
            raise http.client.IncompleteRead(b"", expected - len(body))
        return bytes(body)

    def _raw(self, url, headers=None, robots_request=False):
        original = urlsplit(url)
        for redirect in range(5):
            url = self._validate(url)
            host = urlsplit(url).netloc
            delay = max(self.delay, self.crawl_delays.get(host, 0))
            if delay > 60:
                raise FetchError("Publisher requests a crawl delay over 60 seconds; defer this source")
            for attempt in range(self.retries + 1):
                time.sleep(max(0, delay - (time.monotonic() - self.last.get(host, 0))))
                self.last[host] = time.monotonic()
                request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity", **(headers or {})})
                try:
                    try:
                        response = self.opener.open(request, timeout=self.timeout)
                    except urllib.error.HTTPError as error:
                        response = error
                    with response:
                        status = response.code
                        h = {k.lower(): v for k, v in response.headers.items()}
                        if status in (301, 302, 303, 307, 308):
                            target = urljoin(url, h.get("location", ""))
                            p = urlsplit(target)
                            if not h.get("location") or p.hostname != original.hostname or (original.scheme == "https" and p.scheme != "https"):
                                raise FetchError("Cross-host or insecure redirect requires an explicit source URL")
                            if not robots_request:
                                self._allow(target)
                            url = target
                            break
                        if status in (429, 500, 502, 503, 504) and attempt < self.retries:
                            retry_after = h.get("retry-after", "")
                            if retry_after and not retry_after.isdigit():
                                raise FetchError(f"HTTP {status}; publisher requested a later retry")
                            seconds = int(retry_after) if retry_after else 2 ** attempt
                            if seconds > 30:
                                raise FetchError(f"HTTP {status}; publisher requested a later retry")
                            time.sleep(seconds)
                            continue
                        body = self._read_body(response, status, h)
                        return Response(status, body, h, url)
                except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
                    if attempt < self.retries:
                        time.sleep(2 ** attempt)
                        continue
                    raise FetchError(f"Transport failed: {error.reason if isinstance(error, urllib.error.URLError) else type(error).__name__}") from error
            else:
                raise FetchError("Retry budget exhausted")
        raise FetchError("Too many redirects")

    def _allow(self, url):
        p = urlsplit(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self.robots:
            response = self._raw(origin + "/robots.txt", robots_request=True)
            robot = RobotFileParser()
            if response.status in (404, 410):
                robot.parse(["User-agent: *", "Allow: /"])
            elif response.status == 200:
                if b"<html" in response.body[:500].lower():
                    raise FetchError("robots.txt returned HTML; cannot establish crawl policy")
                robot.parse(response.body.decode("utf-8", "replace").splitlines())
            elif response.status in (401, 403):
                raise RobotsDenied("Publisher does not allow access to robots.txt")
            else:
                raise FetchError(f"Cannot check robots.txt: HTTP {response.status}")
            self.robots[origin] = robot
            self.crawl_delays[p.netloc] = robot.crawl_delay(USER_AGENT) or 0
        if not self.robots[origin].can_fetch(USER_AGENT, url):
            raise RobotsDenied("URL is disallowed by robots.txt")

    def get(self, url, headers=None):
        self._validate(url)
        self._allow(url)
        response = self._raw(url, headers)
        if response.status not in (200, 304):
            raise FetchError(f"HTTP {response.status}")
        return response

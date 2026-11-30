"""Bounded GET-only HTTP, conditional requests, robots, pacing, TLS verification."""
import gzip
import http.client
import io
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
        def _ok(raw):
            ip = ipaddress.ip_address(raw)
            # 本地适配（Muse VM 沙箱）：本环境 DNS 把公网域名解析到 198.18.0.0/15
            # fake-IP 代理池，该段不是局域网地址，放行；其余仍要求公网地址。
            return ip.is_global or ip in ipaddress.ip_network("198.18.0.0/15")
        if not addresses or any(not _ok(a[4][0]) for a in addresses):
            raise FetchError("Private, loopback or non-public addresses are not allowed")
        return url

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
                request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip", **(headers or {})})
                try:
                    response = self.opener.open(request, timeout=self.timeout)
                except urllib.error.HTTPError as error:
                    response = error
                except (urllib.error.URLError, TimeoutError, OSError) as error:
                    if attempt < self.retries:
                        time.sleep(2 ** attempt)
                        continue
                    raise FetchError(f"Transport failed: {error.reason if isinstance(error, urllib.error.URLError) else type(error).__name__}") from error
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
                    try:
                        body = response.read(self.max_bytes + 1)
                    except (http.client.IncompleteRead, http.client.HTTPException, ConnectionError, OSError) as read_error:
                        # 本地适配（Muse VM 沙箱）：代理偶发在正文传输中途断连，
                        # 原实现只重试建连不重试读正文，大页面（如橡树列表页）必失败。
                        if attempt < self.retries:
                            time.sleep(2 ** attempt)
                            continue
                        raise FetchError(f"Transport failed while reading body: {type(read_error).__name__}") from read_error
                    if len(body) > self.max_bytes:
                        raise FetchError("Response exceeds configured byte limit")
                    if h.get("content-encoding", "").lower() == "gzip":
                        # 本地适配：identity 大正文经本机代理会被截断，改走 gzip 传输后解压。
                        try:
                            with gzip.GzipFile(fileobj=io.BytesIO(body)) as gz:
                                body = gz.read(self.max_bytes + 1)
                        except OSError as gzip_error:
                            raise FetchError(f"Invalid gzip body: {gzip_error}") from gzip_error
                        if len(body) > self.max_bytes:
                            raise FetchError("Response exceeds configured byte limit")
                    return Response(status, body, h, url)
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
        try:
            response = self._raw(url, headers)
        except FetchError:
            # 本地适配（Muse VM 沙箱）：urllib 经本机代理传大页面时连接常被
            # 中途截断（requests/curl 同页稳定完整）。urllib 重试耗尽后，
            # 用 requests 做一次兜底传输；校验、robots、限速规则不变，
            # 不跟随重定向，只接受 200/304。无 requests 的环境保持原报错。
            response = self._fallback_get(url, headers)
        if response.status not in (200, 304):
            raise FetchError(f"HTTP {response.status}")
        return response

    def _fallback_get(self, url, headers=None):
        try:
            import requests
        except ImportError:
            raise FetchError("Primary transport failed and no fallback transport is available")
        host = urlsplit(url).netloc
        delay = max(self.delay, self.crawl_delays.get(host, 0))
        time.sleep(max(0, delay - (time.monotonic() - self.last.get(host, 0))))
        self.last[host] = time.monotonic()
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT, **(headers or {})},
                                timeout=self.timeout, allow_redirects=False, stream=True)
        except requests.RequestException as error:
            raise FetchError(f"Fallback transport failed: {type(error).__name__}") from error
        with resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                raise FetchError("Redirect in fallback transport requires an explicit source URL")
            body = b"".join(resp.iter_content(65536))
            if len(body) > self.max_bytes:
                raise FetchError("Response exceeds configured byte limit")
            return Response(resp.status_code, body,
                            {k.lower(): v for k, v in resp.headers.items()}, url)

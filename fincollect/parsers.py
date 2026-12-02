"""Deterministic parsers: never execute scripts embedded in source pages."""
import hashlib
import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit, unquote

TRACKING = {"fbclid", "gclid", "mc_cid", "mc_eid", "sfvrsn"}


def canonical_url(value, base=""):
    p = urlsplit(urljoin(base, html.unescape(value.strip())))
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        raise ValueError("Only credential-free HTTP(S) URLs are supported")
    host = p.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    if p.port and p.port != (443 if p.scheme == "https" else 80):
        host += f":{p.port}"
    query = sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                   if not k.lower().startswith("utm_") and k.lower() not in TRACKING)
    return urlunsplit((p.scheme.lower(), host, p.path or "/", urlencode(query), ""))


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain(value, limit=1000):
    p = Text()
    p.feed(value or "")
    return re.sub(r"\s+", " ", " ".join(p.parts)).strip()[:limit]


def parsed_date(value):
    if not value:
        return None
    value = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            datetime.strptime(value, "%Y-%m-%d")
            return value  # Date precision is preserved; do not invent midnight UTC.
        except ValueError:
            return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
        except (ValueError, TypeError, OverflowError):
            return None
    return date.astimezone(timezone.utc).isoformat() if date.tzinfo else None


def make_item(url, title, base, *, summary="", published=None, modified=None, title_source="publisher"):
    return {"id": digest(canonical_url(url, base)), "url": canonical_url(url, base),
            "title": plain(title, 500), "title_source": title_source,
            "summary": plain(summary, 1000), "published_at": parsed_date(published),
            "published_raw": published or None, "modified_at": parsed_date(modified),
            "content_type": "pdf" if urlsplit(url).path.lower().endswith(".pdf") else "web",
            "evidence_level": "listing_metadata"}


def allowed(url, source):
    host = urlsplit(url).hostname
    hosts = source.get("allowed_hosts", [urlsplit(source["url"]).hostname])
    return (host in hosts and
            (not source.get("include_url") or re.search(source["include_url"], url)) and
            (not source.get("exclude_url") or not re.search(source["exclude_url"], url)))


def local(tag):
    return tag.rsplit("}", 1)[-1]


def child_text(el, names):
    for child in el:
        if local(child.tag) in names:
            return "".join(child.itertext()).strip()
    return ""


def parse_xml(body, source):
    if re.search(br"<!\s*(DOCTYPE|ENTITY)\b", body, re.I):
        raise ValueError("XML DTD/entity declarations are not accepted")
    root = ET.fromstring(body)
    items = []
    if local(root.tag) == "sitemapindex":
        raise ValueError("Sitemap index: configure a specific child sitemap; no unbounded crawling")
    if local(root.tag) not in ("rss", "RDF", "feed", "urlset"):
        raise ValueError("Not an RSS/Atom feed or URL sitemap")
    for entry in root.iter():
        kind = local(entry.tag)
        if kind not in ("item", "entry", "url"):
            continue
        url = child_text(entry, {"loc"} if kind == "url" else {"link"})
        if kind == "entry":
            url = next((c.get("href", "") for c in entry if local(c.tag) == "link" and c.get("rel", "alternate") == "alternate"), "")
        if not url:
            continue
        try:
            normalized = canonical_url(url, source["url"])
        except ValueError:
            continue
        if not allowed(normalized, source):
            continue
        title = child_text(entry, {"title"})
        inferred = not title
        if inferred:
            title = unquote(urlsplit(normalized).path.rstrip("/").split("/")[-1]).replace("-", " ").replace("_", " ")
        items.append(make_item(normalized, title, source["url"],
                               summary=child_text(entry, {"description", "summary"}),
                               published=child_text(entry, {"pubDate", "published", "date"}),
                               modified=child_text(entry, {"lastmod", "updated"}),
                               title_source="url_slug" if inferred else "publisher"))
    return dedupe(items)


def parse_bsky(body, source):
    """Index only posts authored by the configured, website-verified account."""
    data = json.loads(body)
    if not isinstance(data.get("feed"), list):
        raise ValueError("Bluesky author feed has no posts array")
    items = []
    for entry in data["feed"]:
        post = entry.get("post", {})
        author = post.get("author", {})
        uri = post.get("uri", "")
        record = post.get("record", {})
        if (author.get("did") != source["actor_did"] or
                author.get("handle") != source["actor"] or
                not uri.startswith(f'at://{source["actor_did"]}/app.bsky.feed.post/') or
                entry.get("reason")):
            continue  # Reposts and other authors are not first-party statements.
        rkey = uri.rsplit("/", 1)[-1]
        if not re.fullmatch(r"[a-zA-Z0-9]+", rkey):
            continue
        title = record.get("text", "").strip()
        if not title:
            continue
        url = f'https://bsky.app/profile/{source["actor"]}/post/{rkey}'
        item = make_item(url, title[:500], source["url"],
                         summary=title, published=record.get("createdAt"))
        if allowed(item["url"], source):
            items.append(item)
    return dedupe(items)


def parse_federal_register(body, source):
    """Index SEC-authored notices/rules, never equate them with SEC press releases."""
    data = json.loads(body)
    if not isinstance(data.get("results"), list):
        raise ValueError("Federal Register API has no results array")
    items = []
    for record in data["results"]:
        if not isinstance(record, dict):
            continue
        agencies = record.get("agencies")
        if not isinstance(agencies, list) or not any(
                isinstance(agency, dict) and agency.get("id") == 466 for agency in agencies):
            continue
        url, title = record.get("html_url"), record.get("title")
        if not isinstance(url, str) or not isinstance(title, str) or not title.strip():
            continue
        try:
            item = make_item(url, title, source["url"],
                             summary=f'{record.get("type") or "Federal Register document"}: {record.get("abstract") or ""}',
                             published=record.get("publication_date"))
        except ValueError:
            continue
        if allowed(item["url"], source):
            item["document_number"] = record.get("document_number")
            items.append(item)
    return dedupe(items)


class Listing(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.source, self.anchor, self.items = source, None, []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        # Oaktree publishes its entire listing as HTML-escaped JSON, not <a> tags.
        if self.source["kind"] == "oaktree" and attrs.get("data-items"):
            for record in json.loads(attrs["data-items"]):
                if record.get("MoreLink") and record.get("Title"):
                    self.add(record["MoreLink"], record["Title"], published=record.get("IsoDate"))
        if tag == "a":
            self.anchor = {"href": attrs.get("href", ""), "text": [], "title": attrs.get("title", ""), "class": attrs.get("class", "")}
        if tag == "img" and self.anchor and attrs.get("alt"):
            self.anchor["text"].append(attrs["alt"])

    def handle_data(self, data):
        if self.anchor:
            self.anchor["text"].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor:
            a, self.anchor = self.anchor, None
            if self.source.get("link_class") and self.source["link_class"] not in a["class"].split():
                return
            self.add(a["href"], " ".join(a["text"]) or a["title"])

    def add(self, url, title, **kwargs):
        try:
            item = make_item(url, title, self.source["url"], **kwargs)
        except ValueError:
            return
        if allowed(item["url"], self.source) and len(item["title"]) >= 8 and item["title"].lower() not in ("read more", "learn more", "view more", "read article"):
            self.items.append(item)


def dedupe(items):
    result = {}
    for item in items:
        if not item["title"]:
            continue
        old = result.get(item["id"])
        if old is None or len(item["title"]) > len(old["title"]):
            result[item["id"]] = item
    return list(result.values())


def parse(body, source):
    if source["kind"] == "bsky":
        return parse_bsky(body, source)
    if source["kind"] == "federal_register":
        return parse_federal_register(body, source)
    if source["kind"] in ("feed", "sitemap"):
        return parse_xml(body, source)
    p = Listing(source)
    p.feed(body.decode("utf-8", "replace"))
    return dedupe(p.items)


class Metadata(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.title_parts, self.in_title = {}, [], False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            self.meta[(a.get("property") or a.get("name") or "").lower()] = a.get("content", "")
        if tag == "title":
            self.in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)


def article_metadata(body):
    p = Metadata()
    p.feed(body.decode("utf-8", "replace"))
    return {"title": plain(p.meta.get("og:title") or " ".join(p.title_parts), 500),
            "summary": plain(p.meta.get("og:description") or p.meta.get("description", ""), 1000),
            "published_at": parsed_date(p.meta.get("article:published_time"))}

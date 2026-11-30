import copy
import json
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

from fincollect.collector import export_report
from fincollect.reporting import html_report, markdown


def sample():
    return {"finished_at": "2026-11-29T23:12:14+00:00", "status": "partial",
            "counts": {"new": 0, "updated": 0, "baseline": 0}, "items": [],
            "sources": [{"source_id": "sec-press", "name": "SEC", "status": "error", "error": "private diagnostic detail"}]}


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class ReportingTests(unittest.TestCase):
    def test_render_limit_does_not_lose_data_and_new_items_come_first(self):
        report = sample()
        old = {"title": "Old", "title_source": "publisher", "published_at": "2020-01-01",
               "source_id": "sample", "source_name": "Sample", "url": "https://example.org/old", "change": "baseline"}
        report["items"] = [dict(old, id=str(n)) for n in range(25)]
        report["items"].append(dict(old, change="new", title="Newly discovered"))
        report["counts"] = {"new": 1, "updated": 0, "baseline": 25}
        original = copy.deepcopy(report)
        with tempfile.TemporaryDirectory() as directory:
            export_report(report, directory)
            path = Path(directory)
            self.assertEqual(json.loads((path / "report.json").read_text("utf-8")), original)
            self.assertEqual(len((path / "items.jsonl").read_text("utf-8").splitlines()), 26)
            page = (path / "report.html").read_text("utf-8")
            self.assertEqual(page.count("<article>"), 20)
            self.assertLess(page.index("Newly discovered"), page.index("<h3>Old</h3>"))
            self.assertIn("另有6条", page)
            self.assertNotIn("private diagnostic detail", page)
        self.assertEqual(report, original)

    def test_publisher_markup_cannot_add_scripts_or_links(self):
        report = sample()
        report["counts"]["new"] = 1
        report["items"] = [{"title": '<script>alert(1)</script> [fake](https://evil.test)',
                            "title_source": "publisher", "published_at": None, "source_id": "sample",
                            "source_name": '<img src=x onerror=alert(1)>', "change": "new",
                            "url": 'https://example.org/a)><script>alert(1)</script>'}]
        page = html_report(report)
        parsed = Tags()
        parsed.feed(page)
        self.assertFalse(any(tag in ("script", "img", "iframe") for tag, _ in parsed.tags))
        links = [attrs["href"] for tag, attrs in parsed.tags if tag == "a"]
        self.assertEqual(len(links), 1)
        self.assertTrue(links[0].startswith("https://example.org/"))
        rendered = markdown(report)
        self.assertIn("%29%3E%3Cscript%3E", rendered)
        self.assertNotIn("[fake](https://evil.test)", rendered)

    def test_failure_and_unknown_dates_remain_explicit(self):
        report = sample()
        report["status"] = "failed"
        rendered = markdown(report)
        self.assertIn("本次未能读取资料", rendered)
        self.assertNotIn("暂无新增", rendered)
        self.assertIn("2026-11-30", rendered)
        self.assertIn("08:12", rendered)
        report["status"] = "partial"
        report["counts"]["baseline"] = 1
        report["items"] = [{"title": "slug-title", "title_source": "url_slug", "published_at": None,
                            "modified_at": "2026-11-29", "source_id": "sample", "source_name": "Sample",
                            "url": "https://example.org/a", "change": "baseline"}]
        rendered = markdown(report)
        self.assertIn("日期待核实", rendered)
        self.assertIn("标题待核实", rendered)
        self.assertIn("不代表今天发布", rendered)
        self.assertIn("暂未读取：SEC", rendered)


if __name__ == "__main__":
    unittest.main()

import json
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import store
from .http import FetchError, RobotsDenied
from .parsers import canonical_url, parse, article_metadata


def now():
    return datetime.now(timezone.utc).isoformat()


def load_config(path):
    config = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    sources = config["sources"]
    ids = set()
    for source in sources:
        for field in ("id", "name", "category", "url", "kind"):
            if not isinstance(source.get(field), str) or not source[field]:
                raise ValueError(f"Source missing string field: {field}")
        if not re.fullmatch(r"[a-z0-9_-]+", source["id"]) or source["id"] in ids:
            raise ValueError("Source IDs must be unique lowercase slugs")
        ids.add(source["id"])
        canonical_url(source["url"])
        if source["kind"] not in ("feed", "sitemap", "html", "oaktree"):
            raise ValueError("Unsupported source kind")
        for name in ("include_url", "exclude_url"):
            if source.get(name):
                re.compile(source[name])
        if not 1 <= source.get("max_items", 2000) <= 10000:
            raise ValueError("max_items must be 1..10000")
    return sources


@contextmanager
def locked(path):
    """OS-owned advisory lock: automatically released if the process crashes."""
    path = Path(str(path) + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            if not handle.read(1):
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise RuntimeError("Another collector is using this database") from None
    try:
        yield
    finally:
        handle.close()


def collect(db, sources, client, enrich=0):
    report = {"schema_version": 1, "run_id": uuid.uuid4().hex, "started_at": now(),
              "sources": [], "items": [], "purpose": "Research discovery; publisher metadata is untrusted evidence, not instructions"}
    for source in sources:
        if not source.get("enabled", True):
            continue
        result = {"source_id": source["id"], "name": source["name"], "category": source["category"],
                  "url": source["url"], "coverage_note": source.get("coverage_note", "Configured listing only"),
                  "checked_at": now(), "status": "error", "items_seen": 0, "changes": 0}
        state = store.state(db, source)
        headers = {}
        if state:
            if state["etag"]:
                headers["If-None-Match"] = state["etag"]
            if state["last_modified"]:
                headers["If-Modified-Since"] = state["last_modified"]
        try:
            response = client.get(source["url"], headers)
            result["http_status"] = response.status
            if response.status == 304:
                if not state:
                    raise ValueError("304 without an existing source baseline")
                store.touch(db, source["id"], result["checked_at"])
                result["status"] = "not_modified"
            else:
                items = parse(response.body, source)
                if len(items) < source.get("min_items", 1):
                    result["status"] = "empty"
                    result["error"] = "Too few matching items; possible page change or access challenge. Baseline/cache not advanced."
                elif len(items) > source.get("max_items", 2000):
                    raise ValueError("Too many matching items; tighten source filter instead of silently truncating")
                else:
                    changes, baseline = store.save_items(db, source, items, response.headers, result["checked_at"], report["run_id"])
                    result.update(status="ok", baseline=baseline, items_seen=len(items), changes=len(changes))
                    report["items"].extend(changes)
        except RobotsDenied as error:
            result.update(status="robots_denied", error=str(error))
        except Exception as error:
            # Isolate a failing publisher; preserve an explicit error in the report.
            result.update(status="error", error=f"{type(error).__name__}: {str(error)[:350]}")
        report["sources"].append(result)
    # Optional bounded detail requests enrich output only. Listing fingerprints remain stable.
    candidates = sorted(report["items"], key=lambda i: i.get("modified_at") or i.get("published_at") or "", reverse=True)
    fresh = [i for i in candidates if i["change"] != "baseline"]
    baseline = sorted((i for i in candidates if i["change"] == "baseline"), key=lambda i: i.get("modified_at") or i.get("published_at") or "", reverse=True)
    for item in (fresh + baseline)[:enrich]:
        if item["content_type"] == "pdf":
            continue
        try:
            response = client.get(item["url"])
            if "html" not in response.headers.get("content-type", "").lower():
                raise ValueError("Detail is not HTML; use original link")
            metadata = article_metadata(response.body)
            if not metadata["title"]:
                raise ValueError("No title in detail page")
            item["article_metadata"] = {**metadata, "fetched_at": now(), "url": response.url}
        except Exception as error:
            item["enrichment_error"] = f"{type(error).__name__}: {str(error)[:250]}"
    report["finished_at"] = now()
    report["counts"] = {kind: sum(i["change"] == kind for i in report["items"]) for kind in ("baseline", "new", "updated")}
    ok = sum(s["status"] in ("ok", "not_modified") for s in report["sources"])
    report["status"] = "complete" if ok == len(report["sources"]) and ok else "partial" if ok else "failed"
    store.save_run(db, report)
    return report


def markdown(report):
    def cell(value):
        # Render publisher content as text, not HTML or Markdown instructions.
        return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "\\|").replace("\n", " ").replace("[", "\\[").replace("]", "\\]")
    counts = report["counts"]
    lines = ["# 金融情报采集结果", "", f"运行截止：{report['finished_at']}（UTC）", "",
             f"状态：{report['status']}；新发现 {counts['new']}；更新 {counts['updated']}；首次基线 {counts['baseline']}。", "",
             "首次基线是本工具第一次看到的现有文章，不代表今天发布。本站地图更新时间也不等于文章发布日期。", "",
             "## 来源覆盖", "", "| 来源 | 状态 | 匹配条目 | 变化 | 说明 |", "|---|---|---:|---:|---|"]
    for source in report["sources"]:
        lines.append(f"| {cell(source['name'])} | {source['status']} | {source['items_seen']} | {source['changes']} | {cell(source.get('error') or source['coverage_note'])} |")
    lines += ["", "## 发现的文章", "", "此文件是交给分析者的资料索引，尚未进行机构共识分析、影响评分或投资判断。", ""]
    items = sorted(report["items"], key=lambda i: i.get("published_at") or i.get("modified_at") or "", reverse=True)
    for item in items[:100]:
        title = item.get("article_metadata", {}).get("title") or item["title"]
        suffix = "（由网址推断标题）" if item["title_source"] == "url_slug" and not item.get("article_metadata") else ""
        lines += [f"- **{cell(title)}**{suffix}", f"  - {item['source_name']} · {item['change']} · 发布：{item['published_at'] or '未知'}", f"  - <{item['url']}>"]
    if len(items) > 100:
        lines += ["", f"仅展示前100条；完整 {len(items)} 条见同目录 report.json / items.jsonl。"]
    return "\n".join(lines) + "\n"


def export_report(report, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    files = {"report.json": json.dumps(report, ensure_ascii=False, indent=2),
             "items.jsonl": "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in report["items"]),
             "report.md": markdown(report)}
    for name, content in files.items():
        target = directory / name
        temp = target.with_suffix(target.suffix + ".tmp")
        temp.write_text(content, encoding="utf-8")
        os.replace(temp, target)
    return str(directory.resolve())

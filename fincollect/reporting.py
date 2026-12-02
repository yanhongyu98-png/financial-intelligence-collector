"""Compact reader views; full provenance and diagnostics stay in report.json."""
import html
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from .parsers import canonical_url


SOURCE_NAMES = {
    "fed-press": "美联储", "ecb-press": "欧洲央行", "boj-news": "日本央行",
    "nvidia-news": "英伟达", "oaktree-memos": "橡树资本",
    "jpmorgan-featured": "摩根大通", "jpmorgan-sitemap": "摩根大通",
    "gold-research": "世界黄金协会", "a16z-content": "a16z",
    "sec-press": "SEC", "bis-research": "国际清算银行",
    "sec-federal-register": "美国《联邦公报》·SEC 文件",
    "fed-speeches": "美联储讲话", "ecb-voices": "欧洲央行访谈/讲话",
    "fed-bluesky": "美联储官方社交账号",
}


def text(value):
    return re.sub(r"\s+", " ", str(value)).strip()


def md(value):
    value = html.escape(text(value), quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+.!|~])", r"\\\1", value)


def source_name(source_id, fallback):
    return SOURCE_NAMES.get(source_id, text(fallback))


def view(report):
    # UTC+9 has no daylight saving; avoid requiring the optional tzdata package.
    cutoff = datetime.fromisoformat(report["finished_at"].replace("Z", "+00:00"))
    if cutoff.tzinfo is None:
        raise ValueError("Report cutoff must include a timezone")
    cutoff = cutoff.astimezone(timezone(timedelta(hours=9)))
    failed = [s for s in report["sources"] if s["status"] not in ("ok", "not_modified")]
    counts = report["counts"]
    if report["status"] == "failed":
        summary = "本次未能读取资料，请稍后重试。"
    elif not any(counts.values()):
        summary = "已读取的来源暂无新增或更新。"
    else:
        summary = f"新发现 {counts['new']} 条 · 更新 {counts['updated']} 条 · 首次收录 {counts['baseline']} 条"
    notes = []
    if failed:
        names = "、".join(dict.fromkeys(source_name(s["source_id"], s["name"]) for s in failed))
        notes.append(f"暂未读取：{names}。")
    if counts["baseline"]:
        notes.append("首次收录包含历史资料，不代表今天发布。")
    groups, remaining = [], 20
    for kind, heading in (("new", "新发现"), ("updated", "资料更新"), ("baseline", "首次收录")):
        items = sorted((i for i in report["items"] if i["change"] == kind and
                        (not i.get("brief_review_required") or i.get("brief_candidate"))),
                       key=lambda i: i.get("published_at") or i.get("modified_at") or "", reverse=True)
        rows = []
        for item in items[:remaining]:
            metadata = item.get("article_metadata", {})
            date = item.get("published_at") or metadata.get("published_at")
            title = metadata.get("title") or item["title"]
            if item["title_source"] == "url_slug" and not metadata.get("title"):
                title += "（标题待核实）"
            if item.get("brief_review_required"):
                title += "（简报候选，待核原文）"
            rows.append({"title": text(title), "source": source_name(item["source_id"], item["source_name"]),
                         "url": quote(canonical_url(item["url"]), safe=":/?&=%@,;~!-._"),
                         "date": str(date)[:10] if date else "日期待核实"})
        if rows:
            groups.append((heading, rows))
            remaining -= len(rows)
    omitted = len(report["items"]) - (20 - remaining)
    if omitted:
        notes.append(f"本页展示20条，另有{omitted}条保存在完整数据文件中。")
    return {"date": cutoff.strftime("%Y-%m-%d"), "time": cutoff.strftime("%H:%M"),
            "summary": summary, "groups": groups, "notes": notes}


def markdown(report):
    data = view(report)
    lines = [f"# 金融资料速览｜{data['date']}", "", f"截至 {data['time']}（日本时间）", "",
             f"**{data['summary']}**", ""]
    for heading, rows in data["groups"]:
        lines += [f"## {heading}", ""]
        for row in rows:
            lines += [f"- **{md(row['title'])}**  ",
                      f"  来源：[{md(row['source'])}]({row['url']}) · {md(row['date'])}", ""]
    if data["notes"]:
        lines += [md(" ".join(data["notes"])), ""]
    return "\n".join(lines)


def html_report(report):
    data = view(report)
    esc = html.escape
    sections = []
    for heading, rows in data["groups"]:
        cards = []
        for row in rows:
            cards.append(f'<article><h3>{esc(row["title"])}</h3><p class="source">来源：'
                         f'<a href="{esc(row["url"], quote=True)}" rel="noreferrer">{esc(row["source"])}</a>'
                         f' · {esc(row["date"])}</p></article>')
        sections.append(f'<section><h2>{heading}</h2>{"".join(cards)}</section>')
    notes = " ".join(data["notes"])
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>金融资料速览｜{data['date']}</title>
<style>
body{{margin:0;background:#f5f6f8;color:#182333;font:16px/1.7 system-ui,"Microsoft YaHei",sans-serif}}
main{{max-width:860px;margin:auto;padding:36px 24px}}header{{margin-bottom:26px}}h1{{font-size:28px;margin:0}}
.date,.source,footer{{font-size:14px;color:#566474}}.summary{{padding:18px 22px;border-left:4px solid #256866;background:#e6f0ee;border-radius:8px}}
h2{{font-size:19px;margin:28px 0 12px}}article{{background:white;border:1px solid #e1e6ec;border-radius:10px;padding:16px 20px;margin:10px 0}}
h3{{font-size:17px;margin:0;font-weight:600;overflow-wrap:anywhere}}.source{{margin:8px 0 0}}a{{color:#176663;text-underline-offset:3px}}
footer{{margin-top:24px}}@media(max-width:480px){{main{{padding:24px 16px}}h1{{font-size:23px}}}}
@media print{{body{{background:white}}main{{padding:0}}article{{break-inside:avoid}}}}
</style></head><body><main>
<header><h1>金融资料速览｜{data['date']}</h1><p class="date">截至 {data['time']}（日本时间）</p></header>
<div class="summary">{esc(data['summary'])}</div>{''.join(sections)}
<footer>{esc(notes)}</footer></main></body></html>
'''

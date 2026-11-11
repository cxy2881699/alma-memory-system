#!/usr/bin/env python3
"""Build the bilingual Alma manual: Markdown -> print HTML -> PDF with TOC and bookmarks.

The console screenshots are Chinese-only, so both editions share the same images. The
English edition uses English captions and states that the product UI is Chinese.

Usage:
    python build.py                 # build both editions
    python build.py zh-CN en        # build selected editions
"""
from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

import markdown
from playwright.sync_api import sync_playwright
from pypdf import PdfReader, PdfWriter

MANUAL = Path(__file__).resolve().parent
ROOT = MANUAL.parents[1]
CONTENT = MANUAL / "content"
OUT = MANUAL / "out"
PDF_DIR = MANUAL / "pdf"
CSS = (MANUAL / "assets/manual.css").read_text(encoding="utf-8")

EDITIONS = {
    "zh-CN": {
        "file": "alma-manual-zh-CN.pdf",
        "lang": "zh-CN",
        "title": "Alma 中英双语图文使用手册",
        "subtitle": "从安装到排障，一本写给所有人的操作指南",
        "kicker": "ALMA MEMORY SYSTEM",
        "cover_title": "Alma 记忆系统",
        "cover_subtitle": "中英双语图文使用手册",
        "cover_points": [
            "13 张控制台截图，逐页标注",
            "9 类真实场景，从安装到灾难恢复",
            "6 个可直接交给 Agent 的修复提示词",
        ],
        "cover_foot_left": "中文版 · v0.3 alpha · 2026.11",
        "cover_foot_right": "本地优先 · 可自托管",
        "title_meta": [
            "中文版",
            "对应 Alma 0.3 alpha · 2026 年 11 月",
            "适用于 macOS / Linux，Claude Code、Codex、Cursor、OpenClaw、DeepSeek Harness 及自研 Agent",
        ],
        "title_note": "本手册中的控制台截图来自隔离演示环境，数据均为虚构，右下角标有 DEMO。控制台界面目前只有中文。",
        "toc_label": "目录",
        "toc_intro": "页码为正文页码；PDF 书签包含每一节。",
        "footer_left": "Alma 图文使用手册 · 中文版",
        "bookmark_root": "Alma 图文使用手册",
    },
    "en": {
        "file": "alma-manual-en.pdf",
        "lang": "en",
        "title": "Alma Memory System",
        "subtitle": "An illustrated, practical guide — from first install to disaster recovery",
        "kicker": "ALMA MEMORY SYSTEM",
        "cover_title": "Alma Memory System",
        "cover_subtitle": "An Illustrated Guide for Everyone",
        "cover_points": [
            "13 annotated console screenshots",
            "Nine real-world scenarios, from install to recovery",
            "Six copy-ready repair prompts for your agent",
        ],
        "cover_foot_left": "English edition · v0.3 alpha · Nov 2026",
        "cover_foot_right": "Local-first · self-hosted",
        "title_meta": [
            "English edition",
            "For Alma 0.3 alpha · November 2026",
            "macOS / Linux · Claude Code, Codex, Cursor, OpenClaw, DeepSeek Harness and your own agent",
        ],
        "title_note": "Console screenshots come from an isolated demo environment with fictional data and a DEMO badge. The console UI is currently in Chinese; English captions explain each numbered callout.",
        "toc_label": "Contents",
        "toc_intro": "Page numbers refer to the printed body pages. PDF bookmarks include every section.",
        "footer_left": "Alma · Illustrated Guide · English",
        "bookmark_root": "Alma · Illustrated Guide",
    },
}


def norm(value: str) -> str:
    value = html.unescape(value)
    value = re.sub(r"<[^>]+>", "", value)
    return re.sub(r"[\W_]+", "", value, flags=re.UNICODE).lower()


def render_markdown(path: Path) -> str:
    source = path.read_text(encoding="utf-8")
    # python-markdown has no task-list extension; draw the boxes ourselves so
    # "[ ]" never leaks into the printed page.
    source = re.sub(r"(?m)^(\s*)- \[ \] ", r'\1- <span class="tick"></span> ', source)
    source = re.sub(r"(?m)^(\s*)- \[[xX]\] ", r'\1- <span class="tick tick-on"></span> ', source)
    return markdown.markdown(
        source,
        extensions=["extra", "toc", "sane_lists", "fenced_code", "tables", "attr_list", "md_in_html"],
        extension_configs={"toc": {"permalink": False}},
    )


def headings(body: str) -> list[dict]:
    items = []
    for match in re.finditer(r"<h([23])\b([^>]*)>(.*?)</h\1>", body, re.S | re.I):
        level = int(match.group(1))
        attrs, inner = match.group(2), match.group(3)
        id_match = re.search(r'id="([^"]+)"', attrs)
        if not id_match:
            continue
        title = html.unescape(re.sub(r"<[^>]+>", "", inner)).strip()
        if not title:
            continue
        items.append({"level": level, "id": id_match.group(1), "title": title, "norm": norm(title)})
    return items


def toc_html(items: list[dict], label: str, intro: str) -> str:
    rows = []
    for item in items:
        if item["level"] != 2:
            continue
        rows.append(
            '<div class="toc-item">'
            f'<a href="#{item["id"]}"><span class="toc-t">{html.escape(item["title"])}</span>'
            '<span class="toc-fill"></span>'
            f'<span class="toc-p" data-toc="{item["id"]}">--</span></a>'
            "</div>"
        )
    return f'<nav class="toc"><h2>{html.escape(label)}</h2><p class="toc-intro">{html.escape(intro)}</p>{"".join(rows)}</nav>'


def title_page(edition: dict) -> str:
    meta = "<br>".join(html.escape(line) for line in edition["title_meta"])
    return (
        '<section class="title-page">'
        f'<div class="title-kicker">{html.escape(edition["kicker"])}</div>'
        f"<h1>{html.escape(edition['title'])}</h1>"
        f'<p class="subtitle">{html.escape(edition["subtitle"])}</p>'
        '<div class="title-rule"></div>'
        f'<p class="title-meta">{meta}</p>'
        f'<div class="title-note">{html.escape(edition["title_note"])}</div>'
        "</section>"
    )


def body_html(edition: dict, content: str, items: list[dict]) -> str:
    return f"""<!doctype html>
<html lang="{edition['lang']}">
<head>
<meta charset="utf-8">
<base href="{ROOT.as_uri()}/">
<title>{html.escape(edition['title'])}</title>
<style>{CSS}@page {{ margin: 16mm 18mm 15mm; }}</style>
</head>
<body>
{title_page(edition)}
{toc_html(items, edition['toc_label'], edition['toc_intro'])}
<div class="pdf-marker">ALMA-BODY-START</div>
{content}
</body>
</html>"""


def cover_html(edition: dict) -> str:
    points = "".join(f"<li>{html.escape(line)}</li>" for line in edition["cover_points"])
    return f"""<!doctype html>
<html lang="{edition['lang']}">
<head><meta charset="utf-8"><style>{CSS}@page {{ margin: 0; }}</style></head>
<body>
<section class="cover">
  <div class="cover-mark"></div>
  <div class="cover-body">
    <div class="cover-kicker">{html.escape(edition['kicker'])}</div>
    <h1 class="cover-title">{html.escape(edition['cover_title'])}</h1>
    <p class="cover-title-en">{html.escape(edition['cover_subtitle'])}</p>
    <div class="cover-rule"></div>
    <ul class="cover-points">{points}</ul>
  </div>
  <div class="cover-foot"><span>{html.escape(edition['cover_foot_left'])}</span><span>{html.escape(edition['cover_foot_right'])}</span></div>
</section>
</body>
</html>"""


def load_page(browser, html_text: str):
    # Chromium will not load file:// images from an about:blank document. Write
    # the page to disk and navigate to it so local screenshots actually embed.
    work = ROOT / ".manual-work"
    work.mkdir(parents=True, exist_ok=True)
    html_path = work / "render.html"
    html_path.write_text(html_text, encoding="utf-8")
    page = browser.new_page(viewport={"width": 1240, "height": 1754}, device_scale_factor=1)
    page.goto(html_path.as_uri(), wait_until="load")
    page.wait_for_function("document.fonts && document.fonts.status === 'loaded'", timeout=15000)
    page.wait_for_function(
        "Array.from(document.images).every((img) => img.complete)",
        timeout=15000,
    )
    return page


def footer(edition: dict) -> str:
    return f"""
<div style="width:100%; margin:0 18mm; font-family:'Helvetica Neue','Hiragino Sans GB','Songti SC',Arial;
 font-size:7.6pt; color:#6b7f74; display:flex; justify-content:space-between;">
  <span>{html.escape(edition['footer_left'])}</span>
  <span><span class="pageNumber"></span> / <span class="totalPages"></span></span>
</div>"""


def render_body(browser, edition: dict, html_text: str, target: Path) -> None:
    page = load_page(browser, html_text)
    page.pdf(
        path=str(target),
        format="A4",
        print_background=True,
        display_header_footer=True,
        header_template="<div></div>",
        footer_template=footer(edition),
        margin={"top": "16mm", "bottom": "15mm", "left": "18mm", "right": "18mm"},
    )
    page.close()


def fill_toc(html_text: str, pages: dict[str, int]) -> str:
    for anchor, page_number in pages.items():
        html_text = re.sub(
            rf'(<span class="toc-p" data-toc="{re.escape(anchor)}">)--(</span>)',
            rf"\g<1>{page_number}\g<2>",
            html_text,
        )
    return html_text


def page_texts(pdf: Path) -> list[str]:
    return [page.extract_text() or "" for page in PdfReader(str(pdf)).pages]


def locate(items: list[dict], texts: list[str]) -> tuple[dict, int]:
    start = 0
    for index, text in enumerate(texts):
        if "ALMABODYSTART" in norm(text):
            start = index
            break
    pages: dict[str, int] = {}
    cursor = start
    for item in items:
        found = None
        for index in range(cursor, len(texts)):
            if item["norm"] and item["norm"] in norm(texts[index]):
                found = index
                break
        if found is None:
            found = cursor
        pages[item["id"]] = found + 1
        cursor = found
    return pages, start


def add_bookmarks(writer: PdfWriter, items: list[dict], pages: dict[str, int], cover_pages: int, root_title: str) -> None:
    root = writer.add_outline_item(root_title, 0)
    parent = root
    last_h2 = None
    for item in items:
        page = pages.get(item["id"])
        if page is None:
            continue
        index = page - 1 + cover_pages
        if item["level"] == 2:
            last_h2 = writer.add_outline_item(item["title"], index, parent=root)
        else:
            writer.add_outline_item(item["title"], index, parent=last_h2 or root)


def verify_links(body: str) -> list[str]:
    problems = []
    for anchor in re.findall(r'href="#([^"]+)"', body):
        if f'id="{anchor}"' not in body:
            problems.append(f"missing anchor #{anchor}")
    for src in re.findall(r'<img[^>]+src="([^"]+)"', body):
        if not src.startswith(("http://", "https://", "data:", "file:")):
            if not (ROOT / src).is_file():
                problems.append(f"missing image {src}")
    return problems


def build(edition_key: str, browser) -> dict:
    edition = EDITIONS[edition_key]
    source = CONTENT / f"{edition_key}.md"
    if not source.is_file():
        raise SystemExit(f"missing content: {source}")

    content = render_markdown(source)
    problems = verify_links(content)
    if problems:
        raise SystemExit("link check failed:\n  " + "\n  ".join(problems))
    items = headings(content)
    if not items:
        raise SystemExit("no headings found")

    OUT.mkdir(parents=True, exist_ok=True)
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    work = OUT / edition_key
    work.mkdir(parents=True, exist_ok=True)

    # Pass 1: reserve TOC layout with placeholder page numbers.
    draft_html = body_html(edition, content, items)
    draft_pdf = work / "body-draft.pdf"
    render_body(browser, edition, draft_html, draft_pdf)
    texts = page_texts(draft_pdf)
    pages, body_start = locate(items, texts)

    # Pass 2: fill numbers. Repeat once if the numbers themselves change pagination.
    final_html = fill_toc(draft_html, pages)
    body_pdf = work / "body.pdf"
    render_body(browser, edition, final_html, body_pdf)
    final_pages, final_start = locate(items, page_texts(body_pdf))
    if final_pages != pages:
        pages = final_pages
        final_html = fill_toc(draft_html, pages)
        render_body(browser, edition, final_html, body_pdf)
        final_pages, final_start = locate(items, page_texts(body_pdf))
        pages = final_pages

    (work / "manual.html").write_text(final_html, encoding="utf-8")
    (work / "toc-pages.json").write_text(
        json.dumps({"body_start_page": body_start + 1, "pages": pages}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # Cover is a separate PDF so it carries no page number.
    cover_pdf = work / "cover.pdf"
    page = load_page(browser, cover_html(edition))
    page.pdf(path=str(cover_pdf), width="210mm", height="297mm", print_background=True,
             margin={"top": "0", "bottom": "0", "left": "0", "right": "0"})
    page.close()

    writer = PdfWriter()
    writer.append(str(cover_pdf))
    writer.append(str(body_pdf))
    add_bookmarks(writer, items, pages, 1, edition["bookmark_root"])
    total = len(writer.pages)
    writer.add_metadata({
        "/Title": edition["title"],
        "/Author": "Alma Memory System",
        "/Subject": edition["subtitle"],
        "/Keywords": "Alma, memory, AI agent, Claude Code, Codex, Cursor, manual",
        "/Creator": "Alma documentation build",
        "/Producer": "Playwright + pypdf",
    })
    # Align PDF viewer page numbers with the printed body numbers.
    try:
        writer.set_page_label(1, total - 1, style="/D", start=1)
    except Exception:
        pass
    final = PDF_DIR / edition["file"]
    with final.open("wb") as handle:
        writer.write(handle)

    return {
        "edition": edition_key,
        "pdf": str(final.relative_to(ROOT)),
        "pages": total,
        "body_pages": total - 1,
        "size_mb": round(final.stat().st_size / 1024 / 1024, 2),
        "headings": len(items),
        "toc_entries": sum(1 for item in items if item["level"] == 2),
    }


def main(argv: list[str]) -> int:
    keys = argv or list(EDITIONS)
    for key in keys:
        if key not in EDITIONS:
            raise SystemExit(f"unknown edition: {key}")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--allow-file-access-from-files", "--font-render-hinting=none"],
        )
        results = [build(key, browser) for key in keys]
        browser.close()
    print(json.dumps({"status": "built", "editions": results}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

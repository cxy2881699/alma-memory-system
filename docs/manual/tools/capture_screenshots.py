#!/usr/bin/env python3
"""Capture deterministic screenshots from the isolated Alma demo console."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

DOCS = Path(__file__).resolve().parents[1]
OUT = DOCS / "out/screenshots"
RAW = OUT / "raw"
URL = "http://127.0.0.1:8899/admin"


SHOTS = {
    "01-overview": {
        "alt_zh": "Alma 控制台概览页，展示记忆总数、Agent、项目、任务和存储状态",
        "alt_en": "Alma console overview with memory, agent, project, task and storage status",
        "selectors": [".local-badge", "#overview-stats", "#storage-details", "#runtime-details"],
    },
    "02-memories-list": {
        "alt_zh": "记忆搜索结果，展示状态、空间、版本和查看依据按钮",
        "alt_en": "Memory search results with status, space, revision and evidence controls",
        "selectors": ["#memory-search", "#memory-result-note", "#memory-list .list-item:first-child",
                      "#memory-list .list-item:first-child .item-actions"],
    },
    "03-memory-detail": {
        "alt_zh": "记忆详情，展示支持依据、原始对话、历史版本和弃用操作",
        "alt_en": "Memory detail with evidence, source conversation, revisions and deprecation controls",
        "selectors": [".inline-detail .memory-content", ".inline-detail .tags", ".inline-detail .kv",
                      ".inline-detail .evidence"],
        "full_page": True,
    },
    "04-activity-conversations": {
        "alt_zh": "活动页的对话视图，展示各 Agent 最近上传与最近召回时间",
        "alt_en": "Conversation activity with each agent's last capture and recall time",
        "selectors": ["[data-activity=conversations]", "#activity-agent", "#activity-agents",
                      "#activity-list .list-item:first-child"],
    },
    "05-activity-extractions": {
        "alt_zh": "活动页的提取视图，展示认知提交涉及的动作和记忆",
        "alt_en": "Extraction activity showing cognitive commits and their memory changes",
        "selectors": ["[data-activity=extractions]", "#activity-list .list-item:first-child",
                      "#activity-list .tags"],
    },
    "06-activity-recalls": {
        "alt_zh": "活动页的召回视图，展示每轮注入的问题与命中的记忆",
        "alt_en": "Recall activity showing each query and the memories injected into the turn",
        "selectors": ["[data-activity=recalls]", "#activity-list .list-item:first-child",
                      "#activity-list .list-item:first-child .item-meta"],
    },
    "07-graph-layered": {
        "alt_zh": "记忆图谱分层视图，展示 Agent、对话、经历、记忆和实体的层级关系",
        "alt_en": "Layered memory graph showing agents, conversations, episodes, memories and entities",
        "selectors": ["#graph-summary", "#graph-canvas"],
        "viewport": [1440, 1200],
        "wait": 3.0,
    },
    "08-graph-entities": {
        "alt_zh": "记忆图谱实体关系视图，展示人物、项目、工具和关系标签",
        "alt_en": "Entity-relation graph showing people, projects, tools and relationship labels",
        "selectors": ["#graph-summary", "#graph-canvas"],
        "viewport": [1440, 1200],
        "wait": 3.0,
    },
    "09-jobs-sync": {
        "alt_zh": "任务与同步页，展示后台任务、同步状态和重建索引操作",
        "alt_en": "Jobs and sync page with background jobs, sync state and index rebuild controls",
        "selectors": ["#process-jobs", "#sync-now", "#rebuild-index", "#job-sync-details", "#jobs-list"],
        "full_page": True,
    },
    "10-access": {
        "alt_zh": "接入页，展示自研 Agent 注册表单和已接入 Agent 列表",
        "alt_en": "Access page with the custom-agent registration form and connected agents",
        "selectors": ["#agent-form", "#agent-name", "#agent-kind", "#agents-list"],
    },
    "11-settings-models": {
        "alt_zh": "设置页的模型与向量配置，密钥输入框保持为空",
        "alt_en": "Model and embedding settings with empty credential fields",
        "selectors": ["#preset-form", "#preset-select", "#preset-key", "#model-mode", "#purpose-rows"],
        "viewport": [1440, 1200],
    },
    "12-settings-connections": {
        "alt_zh": "设置页的 GitHub 仓库与 Neo4j 连接区域",
        "alt_en": "GitHub repository and Neo4j connection settings",
        "selectors": ["#repo-form", "#repo-url", "#db-form", "#db-uri"],
        "viewport": [1440, 1200],
        "scroll_to": "#repo-form",
    },
    "13-maintenance-doctor": {
        "alt_zh": "维护页，展示备份规则和 Doctor 本地诊断结果",
        "alt_en": "Maintenance page with backup rules and Doctor diagnostics",
        "selectors": ["#backup-form", "#backup-destination", "#run-doctor", "#doctor-results"],
        "full_page": True,
    },
}


def ready(page: Page) -> None:
    page.goto(URL, wait_until="networkidle")
    page.wait_for_function(
        "() => document.querySelector('#connection')?.textContent?.includes('已连接')",
        timeout=20000,
    )


def click_tab(page: Page, name: str) -> None:
    page.locator(f'[data-tab="{name}"]').click()
    page.wait_for_timeout(350)


def collect_boxes(page: Page, selectors: list[str], full_page: bool) -> list[dict]:
    boxes = page.evaluate(
        """([selectors, fullPage]) => selectors.map((selector, index) => {
          const el = document.querySelector(selector);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          if (fullPage) {
            const width = document.documentElement.scrollWidth;
            const height = document.documentElement.scrollHeight;
            return {index: index + 1, x: (r.left + scrollX) / width, y: (r.top + scrollY) / height,
                    w: r.width / width, h: r.height / height};
          }
          return {index: index + 1, x: r.left / innerWidth, y: r.top / innerHeight,
                  w: r.width / innerWidth, h: r.height / innerHeight};
        }).filter(Boolean)""",
        [selectors, full_page],
    )
    return boxes


def capture(page: Page, name: str, config: dict) -> dict:
    page.wait_for_timeout(int(float(config.get("wait", 0.5)) * 1000))
    if config.get("scroll_to"):
        page.evaluate("(sel) => document.querySelector(sel).scrollIntoView({block: 'start'})",
                      config["scroll_to"])
        page.wait_for_timeout(500)
    full_page = bool(config.get("full_page"))
    target = RAW / f"{name}.png"
    page.screenshot(path=str(target), full_page=full_page, animations="disabled")
    dimensions = page.evaluate(
        "([fullPage]) => fullPage ? [document.documentElement.scrollWidth, document.documentElement.scrollHeight] "
        ": [innerWidth, innerHeight]", [full_page]
    )
    boxes = collect_boxes(page, config["selectors"], full_page)
    return {
        "id": name,
        "raw": f"raw/{name}.png",
        "full_page": full_page,
        "dimensions": dimensions,
        "boxes": boxes,
        "alt_zh": config["alt_zh"],
        "alt_en": config["alt_en"],
    }


def main() -> int:
    RAW.mkdir(parents=True, exist_ok=True)
    layout: list[dict] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
        )
        page = browser.new_page(
            viewport={"width": 1440, "height": 1000},
            device_scale_factor=2,
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
        )
        page.add_init_script(
            "(() => { let s = 0x9e3779b9; Math.random = () => { s ^= s << 13;"
            " s ^= s >>> 17; s ^= s << 5; return ((s >>> 0) / 4294967296); }; })();"
        )
        ready(page)
        layout.append(capture(page, "01-overview", SHOTS["01-overview"]))

        click_tab(page, "memories")
        page.locator("#memory-query").fill("支付")
        page.locator("#memory-search button[type=submit]").click()
        page.wait_for_selector("#memory-list .list-item")
        layout.append(capture(page, "02-memories-list", SHOTS["02-memories-list"]))
        page.locator("#memory-list .list-item .item-actions button").first.click()
        page.wait_for_selector(".inline-detail .memory-content")
        layout.append(capture(page, "03-memory-detail", SHOTS["03-memory-detail"]))

        click_tab(page, "activity")
        page.locator("[data-activity=conversations]").click()
        page.wait_for_selector("#activity-list .list-item")
        layout.append(capture(page, "04-activity-conversations", SHOTS["04-activity-conversations"]))
        page.locator("[data-activity=extractions]").click()
        page.wait_for_selector("#activity-list .list-item")
        layout.append(capture(page, "05-activity-extractions", SHOTS["05-activity-extractions"]))
        page.locator("[data-activity=recalls]").click()
        page.wait_for_selector("#activity-list .list-item")
        layout.append(capture(page, "06-activity-recalls", SHOTS["06-activity-recalls"]))

        page.set_viewport_size({"width": 1440, "height": 1200})
        click_tab(page, "graph")
        page.wait_for_function(
            "() => document.querySelector('#graph-summary')?.textContent?.includes('记忆')",
            timeout=30000,
        )
        page.wait_for_timeout(2500)
        layout.append(capture(page, "07-graph-layered", SHOTS["07-graph-layered"]))
        page.locator("#graph-canvas button", has_text="实体关系").click()
        page.wait_for_timeout(2200)
        layout.append(capture(page, "08-graph-entities", SHOTS["08-graph-entities"]))

        page.set_viewport_size({"width": 1440, "height": 1000})
        click_tab(page, "jobs")
        page.wait_for_selector("#jobs-list table, #jobs-list .empty")
        layout.append(capture(page, "09-jobs-sync", SHOTS["09-jobs-sync"]))

        click_tab(page, "access")
        page.wait_for_selector("#agents-list .list-item")
        layout.append(capture(page, "10-access", SHOTS["10-access"]))

        page.set_viewport_size({"width": 1440, "height": 1200})
        click_tab(page, "settings")
        page.wait_for_function(
            "() => document.querySelectorAll('#provider-select option').length > 0",
            timeout=20000,
        )
        page.wait_for_timeout(800)
        layout.append(capture(page, "11-settings-models", SHOTS["11-settings-models"]))
        layout.append(capture(page, "12-settings-connections", SHOTS["12-settings-connections"]))

        page.set_viewport_size({"width": 1440, "height": 1000})
        click_tab(page, "maintenance")
        page.locator("#run-doctor").click()
        page.wait_for_selector("#doctor-results:not([hidden])", timeout=20000)
        page.wait_for_timeout(500)
        layout.append(capture(page, "13-maintenance-doctor", SHOTS["13-maintenance-doctor"]))

        browser.close()

    (OUT / "layout.json").write_text(json.dumps(layout, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "captured", "count": len(layout), "output": str(RAW)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

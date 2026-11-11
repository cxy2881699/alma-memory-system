#!/usr/bin/env python3
"""Seed the disposable documentation home with entirely fictional memories.

This uses Alma's own repository/cognition APIs with deterministic local data.
It never calls a model provider and never reads a real transcript.
"""
from __future__ import annotations

import json
import os
import sys
import time
from array import array
from datetime import timedelta
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1]
REPO_ROOT = DOCS.parents[1]
sys.path.insert(0, str(REPO_ROOT))

from memhub.hub import MemoryHub  # noqa: E402
from memhub.models import utcnow  # noqa: E402

ROOT = Path("/tmp/alma-manual")
HOME = ROOT / "home"
OS_HOME = ROOT / "os-home"
REAL_HOME = Path.home() / ".agent-memory"


def check_isolation() -> None:
    if HOME.resolve() == REAL_HOME.resolve() or REAL_HOME.resolve() in HOME.resolve().parents:
        raise SystemExit("refusing to seed the production Alma home")
    os.environ["HOME"] = str(OS_HOME)
    os.environ["MEMHUB_HOME"] = str(HOME)


class Demo:
    def __init__(self) -> None:
        self.hub = MemoryHub(HOME, os_home=OS_HOME)
        self.hub.initialize()
        self.hub.set_device_name("studio-mac")
        self.agents = {
            "claude-code": self.hub.register_agent("claude-code", "claude")["agent_id"],
            "codex": self.hub.register_agent("codex", "codex")["agent_id"],
            "cursor": self.hub.register_agent("cursor", "cursor")["agent_id"],
            "pixel-bot": self.hub.register_agent("pixel-bot", "generic")["agent_id"],
        }
        self.memory_ids: list[str] = []
        self.episodes: dict[str, str] = {}

    def project(self, slug: str, name: str, privacy: str = "normal") -> Path:
        folder = OS_HOME / "workspace" / slug
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ".agent-memory.json").write_text(
            json.dumps({"project": name, "privacy": privacy}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return folder

    def turn(self, agent: str, session: str, cwd: Path, when_offset: int, user: str, assistant: str,
             proposals: list[dict], episode: dict | None = None, relations: list[dict] | None = None,
             tools: list[dict] | None = None) -> None:
        agent_id = self.agents[agent]
        occurred = (utcnow() - timedelta(days=when_offset)).timestamp()
        receipt = self.hub.capture_turns(agent_id, session, [{
            "native_turn_id": f"{session}-{when_offset}-{len(self.memory_ids)}",
            "user_text": user,
            "assistant_text": assistant,
            "tools": tools or [],
            "occurred_at": occurred,
        }], cwd=str(cwd))
        event_id = receipt["items"][0]["event_id"]
        event = self.hub.repository.get_event(event_id)
        commit = self.hub.cognition.apply_extraction(
            event, proposals, {}, "demo/manual-v1",
            extra={"episode": episode or {"op": "none"}, "relations": relations or []},
        )
        self.memory_ids.extend(commit.memory_ids)
        self.hub._touch(agent_id, "capture")

    def remember(self, content: str, quote: str, *, agent: str, scope: str = "user",
                 memory_type: str = "fact", when_offset: int = 0, entities: list[dict] | None = None,
                 keywords: list[str] | None = None) -> None:
        cwd = OS_HOME / "workspace" / "shared"
        cwd.mkdir(parents=True, exist_ok=True)
        self.turn(agent, "demo-shared", cwd, when_offset, quote, "已记录。", [{
            "op": "add", "type": memory_type, "scope": scope, "content": content,
            "epistemic": "explicit", "confidence": 0.93,
            "evidence": [{"role": "user", "quote": quote}],
            "entities": entities or [], "keywords": keywords or [],
        }])

    def seed(self) -> None:
        shop = self.project("aurora-shop", "Aurora Shop")
        notes = self.project("lumen-notes", "Lumen Notes", privacy="local")
        game = self.project("orbit-game", "Orbit Game")

        # A deprecated earlier choice gives the screenshots a realistic status mix.
        self.turn("claude-code", "shop-payment-01", shop, 19,
                  "支付最初考虑 Stripe。", "已记录最初的支付候选。", [{
                      "op": "add", "type": "decision", "content": "支付最初考虑使用 Stripe。",
                      "epistemic": "explicit", "confidence": 0.9,
                      "evidence": [{"role": "user", "quote": "支付最初考虑使用 Stripe。"}],
                      "entities": [{"name": "Stripe", "type": "tool"}],
                      "keywords": ["支付", "Stripe", "旧方案"],
                  }])
        if self.memory_ids:
            self.hub.deprecate(self.memory_ids[-1], reason="演示：支付方案已经更换")

        self.turn("claude-code", "shop-payment-02", shop, 17,
                  "Aurora Shop 的支付方案最终选 Northpay，Stripe 方案已经弃用。",
                  "收到，支付将使用 Northpay。", [{
                      "op": "add", "type": "decision",
                      "content": "Aurora Shop 使用 Northpay 处理支付。",
                      "epistemic": "explicit", "confidence": 0.97,
                      "evidence": [{"role": "user", "quote": "支付方案最终选 Northpay"}],
                      "entities": [
                          {"name": "Northpay", "type": "tool", "aliases": ["支付服务"]},
                          {"name": "Stripe", "type": "tool"},
                          {"name": "Aurora Shop", "type": "project"},
                      ],
                      "keywords": ["支付", "Northpay", "决定"],
                  }],
                  episode={"op": "new", "title": "确定 Aurora Shop 支付方案",
                           "goal": "选择支持全球结算的支付服务",
                           "step": {"kind": "decision", "text": "最终选择 Northpay", "quote": "支付方案最终选 Northpay"}},
                  relations=[{"subject": "Aurora Shop", "predicate": "使用", "object": "Northpay",
                              "quote": "支付方案最终选 Northpay"}])

        self.turn("codex", "shop-owner-01", shop, 14,
                  "首页改版由张伟负责，支付对账由李娜负责。",
                  "负责人已经记录。", [
                      {"op": "add", "type": "fact", "content": "首页改版由张伟负责。",
                       "epistemic": "explicit", "confidence": 0.92,
                       "evidence": [{"role": "user", "quote": "首页改版由张伟负责"}],
                       "entities": [{"name": "张伟", "type": "person"}, {"name": "首页", "type": "component"}],
                       "keywords": ["负责人", "首页", "张伟"]},
                      {"op": "add", "type": "fact", "content": "支付对账由李娜负责。",
                       "epistemic": "explicit", "confidence": 0.92,
                       "evidence": [{"role": "user", "quote": "支付对账由李娜负责"}],
                       "entities": [{"name": "李娜", "type": "person"}, {"name": "支付对账", "type": "component"}],
                       "keywords": ["负责人", "支付", "李娜"]},
                  ],
                  relations=[
                      {"subject": "张伟", "predicate": "负责", "object": "首页", "quote": "首页改版由张伟负责"},
                      {"subject": "李娜", "predicate": "负责", "object": "支付对账", "quote": "支付对账由李娜负责"},
                  ])

        self.turn("cursor", "shop-test-01", shop, 11,
                  "Aurora Shop 提交前统一运行 pnpm test，不要使用 npm。",
                  "已把测试约定加入项目记忆。", [{
                      "op": "add", "type": "convention",
                      "content": "Aurora Shop 提交前运行 pnpm test，不使用 npm。",
                      "epistemic": "explicit", "confidence": 0.95,
                      "evidence": [{"role": "user", "quote": "提交前统一运行 pnpm test"}],
                      "entities": [{"name": "pnpm", "type": "tool"}, {"name": "Aurora Shop", "type": "project"}],
                      "keywords": ["测试", "pnpm", "约定"],
                  }])

        self.turn("claude-code", "shop-webhook-01", shop, 9,
                  "webhook 一直签名失败，帮我查查。",
                  "先检查签名是否基于原始请求体。", [{
                      "op": "add", "type": "experience",
                      "content": "排查 webhook 签名失败时，应优先检查是否错误地重新序列化了请求体。",
                      "epistemic": "inferred",
                      "conditions": "当 webhook 使用 HMAC 校验且日志显示签名不一致时",
                      "confidence": 0.86,
                      "evidence": [{"role": "user", "quote": "webhook 一直签名失败"}],
                      "entities": [{"name": "webhook", "type": "component"}],
                      "keywords": ["webhook", "签名", "排查"],
                  }],
                  episode={"op": "new", "title": "排查 webhook 签名失败",
                           "goal": "让支付回调通过签名校验",
                           "step": {"kind": "goal", "text": "webhook 持续签名失败", "quote": "webhook 一直签名失败"}})

        webhook_episode = next((e.id for e in self.hub.repository.list_episodes()
                                if e.title == "排查 webhook 签名失败"), "")
        self.turn("codex", "shop-webhook-02", shop, 8,
                  "改用原始请求体后 webhook 签名通过了。",
                  "这验证了原始请求体是关键。", [{
                      "op": "add", "type": "experience",
                      "content": "webhook 签名失败时改用原始请求体后通过。",
                      "epistemic": "observed", "confidence": 0.94,
                      "evidence": [{"role": "user", "quote": "改用原始请求体后 webhook 签名通过了"}],
                      "entities": [{"name": "webhook", "type": "component"}, {"name": "Northpay", "type": "tool"}],
                      "keywords": ["webhook", "原始请求体", "解决"],
                  }],
                  episode={"op": "continue", "target_id": webhook_episode, "status": "succeeded",
                           "outcome": "改用原始请求体后签名通过",
                           "step": {"kind": "result", "text": "改用原始请求体后通过",
                                    "quote": "改用原始请求体后 webhook 签名通过了"}})

        self.turn("cursor", "shop-deploy-01", shop, 6,
                  "Aurora Shop 的部署平台是 Fly.io，区域选香港 hkg。",
                  "部署信息已记录。", [{
                      "op": "add", "type": "decision", "content": "Aurora Shop 部署在 Fly.io 香港区域 hkg。",
                      "epistemic": "explicit", "confidence": 0.91,
                      "evidence": [{"role": "user", "quote": "部署平台是 Fly.io"}],
                      "entities": [{"name": "Fly.io", "type": "tool"}, {"name": "Aurora Shop", "type": "project"}],
                      "keywords": ["部署", "Fly.io", "hkg"],
                  }])

        self.turn("claude-code", "notes-privacy-01", notes, 5,
                  "Lumen Notes 只保存在本机，不要同步，也不要把内容发给远程模型。",
                  "已按本机隐私要求记录。", [{
                      "op": "add", "type": "preference",
                      "content": "Lumen Notes 项目只在本机处理，不同步、不发送给远程模型。",
                      "epistemic": "explicit", "confidence": 0.98,
                      "evidence": [{"role": "user", "quote": "Lumen Notes 只保存在本机"}],
                      "entities": [{"name": "Lumen Notes", "type": "project"}],
                      "keywords": ["隐私", "本机", "Lumen Notes"],
                  }])

        self.turn("codex", "notes-style-01", notes, 4,
                  "Markdown 笔记统一使用中文标题。",
                  "中文标题约定已记录。", [{
                      "op": "add", "type": "convention", "content": "Markdown 笔记统一使用中文标题。",
                      "epistemic": "explicit", "confidence": 0.9,
                      "evidence": [{"role": "user", "quote": "Markdown 笔记统一使用中文标题"}],
                      "entities": [{"name": "Markdown", "type": "tool"}],
                      "keywords": ["Markdown", "中文标题", "约定"],
                  }])

        self.turn("claude-code", "game-story-01", game, 3,
                  "Orbit Game 的主角林岚在第三章发现旧地图。",
                  "剧情节点已记录。", [{
                      "op": "add", "type": "fact", "content": "主角林岚在第三章发现旧地图。",
                      "epistemic": "explicit", "confidence": 0.93,
                      "evidence": [{"role": "user", "quote": "主角林岚在第三章发现旧地图"}],
                      "entities": [
                          {"name": "林岚", "type": "person"},
                          {"name": "第三章", "type": "concept"},
                          {"name": "旧地图", "type": "concept"},
                          {"name": "Orbit Game", "type": "project"},
                      ],
                      "keywords": ["剧情", "林岚", "旧地图"],
                  }],
                  episode={"op": "new", "title": "设计第三章主线与支线",
                           "goal": "确定第三章的剧情推进方式",
                           "step": {"kind": "goal", "text": "林岚在第三章发现旧地图",
                                    "quote": "主角林岚在第三章发现旧地图"}})

        story_episode = next((e.id for e in self.hub.repository.list_episodes()
                              if e.title == "设计第三章主线与支线"), "")
        self.turn("codex", "game-story-02", game, 2,
                  "Orbit Game 第三章主线是找到灯塔，支线是修复电台。",
                  "主线与支线已拆分。", [{
                      "op": "add", "type": "decision", "content": "第三章主线是找到灯塔，支线是修复电台。",
                      "epistemic": "explicit", "confidence": 0.9,
                      "evidence": [{"role": "user", "quote": "第三章主线是找到灯塔"}],
                      "entities": [{"name": "灯塔", "type": "concept"}, {"name": "电台", "type": "concept"},
                                   {"name": "Orbit Game", "type": "project"}],
                      "keywords": ["第三章", "主线", "支线"],
                  }],
                  episode={"op": "continue", "target_id": story_episode, "status": "ongoing",
                           "step": {"kind": "note", "text": "主线寻找灯塔，支线修复电台",
                                    "quote": "第三章主线是找到灯塔"}})

        self.turn("cursor", "game-tech-01", game, 1,
                  "Orbit Game 使用 Godot 4.3，美术风格是像素风。",
                  "引擎和美术方向已记录。", [{
                      "op": "add", "type": "decision", "content": "Orbit Game 使用 Godot 4.3，美术风格为像素风。",
                      "epistemic": "explicit", "confidence": 0.95,
                      "evidence": [{"role": "user", "quote": "游戏使用 Godot 4.3"}],
                      "entities": [{"name": "Godot 4.3", "type": "tool"}, {"name": "Orbit Game", "type": "project"}],
                      "keywords": ["Godot", "像素风", "技术栈"],
                  }], relations=[{"subject": "Orbit Game", "predicate": "使用", "object": "Godot 4.3",
                                  "quote": "游戏使用 Godot 4.3"}])

        self.turn("pixel-bot", "automation-01", OS_HOME / "workspace", 0,
                  "每天 09:00 生成项目简报并发到工作台。",
                  "自动化任务已记录。", [{
                      "op": "add", "type": "todo", "content": "每天 09:00 生成项目简报并发送到工作台。",
                      "epistemic": "explicit", "confidence": 0.9,
                      "evidence": [{"role": "user", "quote": "每天 09:00 生成项目简报"}],
                      "entities": [{"name": "项目简报", "type": "concept"}],
                      "keywords": ["自动化", "简报", "09:00"],
                  }])

        self.remember("所有 Agent 回复使用简体中文。", "所有 Agent 回复使用简体中文。",
                      agent="claude-code", when_offset=25, keywords=["偏好", "中文"])
        self.remember("生产环境操作必须先备份，并等待用户确认。", "生产环境操作必须先备份，并等待用户确认。",
                      agent="codex", when_offset=22, memory_type="convention",
                      keywords=["安全", "生产环境", "备份"])

        # Local bare Git remote: screenshots show a healthy sync state without
        # ever connecting to GitHub or exposing a real repository URL.
        try:
            bare = ROOT / "remote.git"
            if not bare.exists():
                import subprocess
                subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(bare)], check=True,
                               capture_output=True)
            self.hub.repository.set_remote(str(bare))
            self.hub.push()
            # The first pull may catch the graph up from Git and therefore clear
            # vectors; all deterministic demo vectors are added only after this.
            self.hub.pull()
        except Exception as exc:
            print(f"warning: local sync demo not configured: {exc}", file=sys.stderr)

        # Leave no confusing pending extraction jobs in the demo queue.
        for idx in range(6):
            self.hub.runtime.enqueue("extract", {"demo_event": f"evt-demo-{idx}"})
        for _ in range(40):
            claimed = self.hub.runtime.claim("extract")
            if not claimed:
                break
            self.hub.runtime.complete_job(claimed["id"])

        # Keep one inactive memory so the "包含已停用" flow is visible.
        memories = self.hub.repository.list_memories()
        markdown = next((m for m in memories if m.content.startswith("Markdown 笔记")), None)
        if markdown:
            self.hub.deprecate(markdown.id, reason="演示：笔记规范已经更新")

        # A configured but offline demo provider makes the UI show the configured
        # state without ever contacting a model service.
        self.hub.configure_model_provider(
            {"id": "demo-model", "name": "演示模型", "api_type": "openai",
             "base_url": "https://example.invalid/v1", "model": "demo-model-v1"},
            "demo-placeholder-not-a-real-key",
            {"extract": {"provider_id": "demo-model", "model": ""},
             "consolidate": {"provider_id": "demo-model", "model": ""}},
        )
        self.hub.use_embedding("demo-model", "demo-embedding-v1")

        # A local, deterministic vector for every memory makes the graph/vector
        # panels realistic without calling an embedding service. The model key
        # must match Embedder.model_id() or the next Hub startup will clear it.
        memories = self.hub.repository.list_memories()
        vectors = {m.id: [((i + j) % 17) / 100 for j in range(1024)] for i, m in enumerate(memories)}
        self.hub.index.set_memory_vectors(vectors, self.hub.embedder.model_id(), 1024)
        for i in range(32):
            self.hub.vectors.put(f"demo-cache-{i}", array("f", [((i + j) % 13) / 50 for j in range(1024)]))

        # Representative recall history.
        ids = self.memory_ids
        for idx, query in enumerate([
            "支付方案用的是哪家？",
            "首页改版谁负责？",
            "webhook 签名怎么解决？",
            "提交前要跑什么测试？",
        ]):
            agent_id = list(self.agents.values())[idx % 3]
            self.hub.runtime.log_delivery(agent_id, f"demo-recall-{idx}", query, ids[-4:][: 2 + idx % 2],
                                          "fulltext+vector+graph")
            self.hub._touch(agent_id, "recall")

        for idx in range(4):
            self.hub.runtime.log_model_call("extract", "demo-model", "demo-model-v1", True,
                                            720 + idx * 43, 1800 + idx * 120, 320 + idx * 40)

        try:
            self.hub.push()
        except Exception as exc:
            print(f"warning: final local sync failed: {exc}", file=sys.stderr)

        print(json.dumps({
            "status": "seeded",
            "agents": len(self.agents),
            "memories": len(self.hub.repository.list_memories()),
            "episodes": len(self.hub.repository.list_episodes()),
            "entities": len(self.hub.repository.list_entities()),
            "project_dirs": [str(shop), str(notes), str(game)],
        }, ensure_ascii=False))

    def close(self) -> None:
        self.hub.close()


def main() -> int:
    check_isolation()
    demo = Demo()
    try:
        demo.seed()
    finally:
        demo.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

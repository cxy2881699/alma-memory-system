"""Query rewriting in hook_recall: the event-loop bridge, time limits, fallbacks and the late path."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from memhub.model_gateway import ModelGatewayBudgetError

HOOK_LIMIT_S = 2.1  # the hook client gives up at 2.3 s
STRIPE = "Stripe webhook 返回 400，原因是签名密钥配错了"
FOLLOW_UP = "上次那个报错是什么"


class RewriteGateway:
    """Fake model gateway with per-purpose configuration, latency and failures."""

    def __init__(self, purposes: set[str], *, local: bool = False, delay: dict[str, float] | None = None,
                 fail: dict[str, Exception] | None = None, intent: str = "recall",
                 queries: list[str] | None = None):
        self.purposes = purposes
        self.local = local
        self.delay = delay or {}
        self.fail = fail or {}
        self.intent = intent
        self.queries = queries if queries is not None else ["Stripe webhook 400"]
        self.calls: list[tuple[str, Any]] = []

    def configured(self, purpose: str) -> bool:
        return purpose in self.purposes

    def is_local(self, purpose: str) -> bool:
        return self.local and purpose in self.purposes

    def active_model_version(self, purpose: str) -> str:
        return "fake/model"

    async def generate_json(self, purpose: str, system: str, payload: Any) -> Any:
        self.calls.append((purpose, payload))
        await asyncio.sleep(self.delay.get(purpose, 0))
        if purpose in self.fail:
            raise self.fail[purpose]
        if purpose == "rewrite_classify":
            return {"intent": self.intent}
        return {"reformulated_queries": self.queries, "resolved_refs": {}}

    async def aclose(self) -> None:
        pass


@pytest.fixture
def loop_hub(hub):
    """The hub with a running event loop in a background thread, as the server provides."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    hub.loop = loop
    yield hub
    hub.loop = None
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=5)
    loop.close()


def use(hub, gateway: RewriteGateway) -> RewriteGateway:
    hub.gateway = gateway
    hub.cognition.gateway = gateway
    return gateway


def audit_kinds(hub) -> list[str]:
    return [row["kind"] for row in hub.runtime.db.execute("SELECT kind FROM events_log")]


def strategies(hub) -> list[str]:
    return [row["strategy_version"] for row in hub.runtime.db.execute("SELECT strategy_version FROM deliveries ORDER BY id")]


def wait_for_mid(hub, agent: str, session: str, timeout: float = 6.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        context = hub.hook_mid(agent, session)["context"]
        if context:
            return context
        time.sleep(0.1)
    return ""


@pytest.fixture
def stripe(loop_hub, two_agents):
    a, b = two_agents
    loop_hub.remember(a, STRIPE, scope="user", memory_type="experience")
    return loop_hub, b


def test_rewrite_finds_what_the_literal_prompt_cannot(stripe):
    hub, b = stripe
    gateway = use(hub, RewriteGateway({"rewrite_expand"}))
    assert hub.hook_recall(b, "s", "Stripe webhook 配置报 400")["context"]
    hub.runtime.db.execute("DELETE FROM session_memories")  # let the follow-up deliver it again
    hub.runtime.db.commit()
    result = hub.hook_recall(b, "s", FOLLOW_UP)
    assert "Stripe" in result["context"]
    assert strategies(hub)[-1] == "recall-v2-rewrite"
    assert gateway.calls == [("rewrite_expand", {"history": ["Stripe webhook 配置报 400"], "prompt": FOLLOW_UP})]


def test_history_window_excludes_current_turn(stripe):
    hub, b = stripe
    gateway = use(hub, RewriteGateway({"rewrite_expand"}))
    for i in range(1, 4):
        hub.hook_recall(b, "s", f"第{i}轮问题")
    hub.hook_recall(b, "s", FOLLOW_UP)
    assert gateway.calls[-1][1]["history"] == ["第1轮问题", "第2轮问题", "第3轮问题"]


def test_rewrite_skipped_without_expand(stripe):
    hub, b = stripe
    gateway = use(hub, RewriteGateway({"rewrite_classify"}))
    assert hub.hook_recall(b, "s", FOLLOW_UP)["context"] == ""
    assert gateway.calls == []


def test_rewrite_skipped_when_rule_gate_does_not_match(stripe):
    hub, b = stripe
    gateway = use(hub, RewriteGateway({"rewrite_expand"}))
    hub.hook_recall(b, "s", "给这个接口加 email 校验")
    assert gateway.calls == []


def test_rewrite_skipped_when_disabled(stripe):
    hub, b = stripe
    gateway = use(hub, RewriteGateway({"rewrite_expand"}))
    hub.runtime.set_config("settings", {"recall": {"rewrite_enabled": False}})
    hub.hook_recall(b, "s", FOLLOW_UP)
    assert gateway.calls == []


def test_rewrite_skipped_without_event_loop(hub, two_agents):
    _, b = two_agents
    gateway = use(hub, RewriteGateway({"rewrite_expand"}))
    assert hub.loop is None
    hub.hook_recall(b, "s", FOLLOW_UP)
    assert gateway.calls == []


def test_rewrite_skipped_for_private_folder(stripe, project_dir):
    hub, b = stripe
    (Path(project_dir) / ".agent-memory.json").write_text(json.dumps({"privacy": "local"}))
    gateway = use(hub, RewriteGateway({"rewrite_expand"}))
    hub.hook_recall(b, "s", FOLLOW_UP, cwd=project_dir)
    assert gateway.calls == []
    assert "recall.rewrite_skipped" in audit_kinds(hub)


def test_private_folder_rewrites_with_a_local_model(stripe, project_dir):
    hub, b = stripe
    (Path(project_dir) / ".agent-memory.json").write_text(json.dumps({"privacy": "local"}))
    gateway = use(hub, RewriteGateway({"rewrite_expand"}, local=True))
    hub.hook_recall(b, "s", FOLLOW_UP, cwd=project_dir)
    assert [purpose for purpose, _ in gateway.calls] == ["rewrite_expand"]


def test_technical_intent_stops_before_expand(stripe):
    hub, b = stripe
    gateway = use(hub, RewriteGateway({"rewrite_classify", "rewrite_expand"}, intent="technical"))
    assert hub.hook_recall(b, "s", FOLLOW_UP)["context"] == ""
    assert [purpose for purpose, _ in gateway.calls] == ["rewrite_classify"]
    assert strategies(hub)[-1] == "recall-v2"


def test_classify_then_expand_when_both_configured(stripe):
    hub, b = stripe
    gateway = use(hub, RewriteGateway({"rewrite_classify", "rewrite_expand"}))
    assert "Stripe" in hub.hook_recall(b, "s", FOLLOW_UP)["context"]
    assert [purpose for purpose, _ in gateway.calls] == ["rewrite_classify", "rewrite_expand"]


def test_classify_timeout_falls_back(stripe):
    hub, b = stripe
    gateway = use(hub, RewriteGateway({"rewrite_classify", "rewrite_expand"}, delay={"rewrite_classify": 2.0}))
    began = time.monotonic()
    result = hub.hook_recall(b, "s", FOLLOW_UP)
    assert time.monotonic() - began < HOOK_LIMIT_S
    assert result["context"] == ""
    assert [purpose for purpose, _ in gateway.calls] == ["rewrite_classify"]  # expand not reached in time


def test_rewrite_timeout_falls_back_then_late(stripe):
    hub, b = stripe
    use(hub, RewriteGateway({"rewrite_expand"}, delay={"rewrite_expand": 2.0}))
    began = time.monotonic()
    result = hub.hook_recall(b, "s", FOLLOW_UP)
    assert time.monotonic() - began < HOOK_LIMIT_S
    assert result["context"] == "" and strategies(hub)[-1] == "recall-v2"
    assert "Stripe" in wait_for_mid(hub, b, "s")
    assert "recall.rewrite_late" in audit_kinds(hub)
    assert hub.hook_mid(b, "s")["context"] == ""  # delivered once


def test_rewrite_error_falls_back(stripe):
    hub, b = stripe
    use(hub, RewriteGateway({"rewrite_expand"}, fail={"rewrite_expand": ModelGatewayBudgetError("budget")}))
    result = hub.hook_recall(b, "s", FOLLOW_UP)
    assert result["context"] == "" and strategies(hub)[-1] == "recall-v2"
    assert "recall.rewrite_failed" in audit_kinds(hub)


def test_rewrite_returning_only_the_prompt_is_no_rewrite(stripe):
    hub, b = stripe
    use(hub, RewriteGateway({"rewrite_expand"}, queries=[FOLLOW_UP, "  "]))
    hub.hook_recall(b, "s", FOLLOW_UP)
    assert strategies(hub)[-1] == "recall-v2"


def test_late_rewrite_does_not_repeat_this_turns_memories(stripe):
    hub, b = stripe
    use(hub, RewriteGateway({"rewrite_expand"}, delay={"rewrite_expand": 1.8}))
    # The literal prompt already finds the memory, so the late rewrite has nothing new to add.
    result = hub.hook_recall(b, "s", "上次 Stripe webhook 返回 400 是什么原因")
    assert "Stripe" in result["context"]
    time.sleep(1.5)
    assert hub.hook_mid(b, "s")["context"] == ""


def test_hook_mid_dedups_pending(hub, two_agents):
    a, b = two_agents
    hub.remember(a, STRIPE, scope="user")
    memory = hub.repository.list_memories()[0]
    from memhub.recall import memory_line

    line = memory_line(memory)
    hub.runtime.put_pending_context(f"{b}|s", line)
    hub.runtime.put_pending_context(f"{b}|s", line)
    context = hub.hook_mid(b, "s")["context"]
    assert context.count(f"#{memory.id}") == 1


def test_private_folder_history_never_reaches_a_remote_model(stripe, project_dir):
    hub, b = stripe
    private = Path(project_dir) / "secret"
    private.mkdir()
    (private / ".agent-memory.json").write_text(json.dumps({"privacy": "local"}))
    gateway = use(hub, RewriteGateway({"rewrite_expand"}))
    hub.hook_recall(b, "s", "私密目录里的 Stripe 密钥", cwd=str(private))
    hub.hook_recall(b, "s", "公开目录的问题", cwd=project_dir)
    hub.hook_recall(b, "s", FOLLOW_UP, cwd=project_dir)
    assert gateway.calls[-1][1]["history"] == ["公开目录的问题"]


def test_private_folder_history_is_kept_for_a_local_model(stripe, project_dir):
    hub, b = stripe
    private = Path(project_dir) / "secret"
    private.mkdir()
    (private / ".agent-memory.json").write_text(json.dumps({"privacy": "local"}))
    gateway = use(hub, RewriteGateway({"rewrite_expand"}, local=True))
    hub.hook_recall(b, "s", "私密目录里的 Stripe 密钥", cwd=str(private))
    hub.hook_recall(b, "s", FOLLOW_UP, cwd=project_dir)
    assert gateway.calls[-1][1]["history"] == ["私密目录里的 Stripe 密钥"]


def test_rewrite_slower_than_the_late_window_is_dropped(stripe):
    hub, b = stripe
    hub.runtime.set_config("settings", {"recall": {"rewrite_late_window_s": 1.6}})
    use(hub, RewriteGateway({"rewrite_expand"}, delay={"rewrite_expand": 2.5}))
    hub.hook_recall(b, "s", FOLLOW_UP)
    time.sleep(2.0)
    assert hub.hook_mid(b, "s")["context"] == ""
    assert "recall.rewrite_failed" in audit_kinds(hub)


def test_rewritten_query_passes_the_same_gate(stripe):
    hub, b = stripe
    use(hub, RewriteGateway({"rewrite_expand"}, queries=["其实 可以 怎么 一下"]))
    result = hub.hook_recall(b, "s", "上次那个东西怎么弄的")
    assert "Stripe" not in result["context"] and strategies(hub)[-1] != "recall-v2-rewrite"

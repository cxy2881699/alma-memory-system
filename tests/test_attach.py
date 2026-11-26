"""Stage 3 of PRD v1.2: one attached line under a top memory (earlier wording, or its process)."""
from __future__ import annotations

from test_structure import say


def _webhook_process(hub, a, b):
    say(hub, a, 1, "webhook 一直签名失败，帮我查查", episode={"op": "new", "title": "排查 webhook 签名", "goal": "签名通过",
        "step": {"kind": "goal", "text": "签名一直失败", "quote": "一直签名失败"}})
    episode = hub.repository.list_episodes()[0]
    say(hub, b, 2, "webhook 换成原始请求体就通过了", [("webhook 签名校验要用原始请求体", "换成原始请求体", [])],
        {"op": "continue", "target_id": episode.id, "status": "succeeded", "outcome": "改用原始请求体",
         "step": {"kind": "result", "text": "改用原始请求体后通过", "quote": "就通过了"}})
    return episode


def test_top_memory_carries_its_process(hub, two_agents):
    a, b = two_agents
    _webhook_process(hub, a, b)
    hub.runtime.set_config("settings", {"recall": {"gate_enabled": False}})  # tiny library: test the line itself
    context = hub.hook_recall(b, "s9", "webhook 签名校验用什么请求体")["context"]
    memory_line = next(line for line in context.splitlines() if "原始请求体" in line and line.startswith("- "))
    lines = context.splitlines()
    attached = lines[lines.index(memory_line) + 1]
    assert attached.startswith("  · 所属过程") or attached.startswith("- [经历")


def test_changed_decision_shows_what_it_was_before(hub, two_agents):
    a, b = two_agents
    hub.remember(a, "生产数据库使用 PostgreSQL", scope="user", memory_type="decision")
    memory = hub.repository.list_memories()[0]
    hub.correct(memory.id, "生产数据库迁移到 MySQL 8")
    hub.runtime.set_config("settings", {"recall": {"gate_enabled": False}})
    context = hub.hook_recall(b, "s", "生产数据库用的什么")["context"]
    assert "MySQL 8" in context and "此前：生产数据库使用 PostgreSQL" in context


def test_attachments_can_be_turned_off(hub, two_agents):
    a, b = two_agents
    hub.remember(a, "生产数据库使用 PostgreSQL", scope="user", memory_type="decision")
    hub.correct(hub.repository.list_memories()[0].id, "生产数据库迁移到 MySQL 8")
    hub.runtime.set_config("settings", {"recall": {"gate_enabled": False, "attach_enabled": False}})
    assert "此前" not in hub.hook_recall(b, "s", "生产数据库用的什么")["context"]


def test_attachment_never_appears_without_its_memory(hub, two_agents):
    a, b = two_agents
    hub.remember(a, "生产数据库使用 PostgreSQL", scope="user", memory_type="decision")
    hub.correct(hub.repository.list_memories()[0].id, "生产数据库迁移到 MySQL 8")
    hub.runtime.set_config("settings", {"recall": {"gate_enabled": False, "max_chars": 120}})
    context = hub.hook_recall(b, "s", "生产数据库用的什么")["context"]
    assert "此前" not in context or "MySQL 8" in context


def test_one_turn_is_quoted_once_for_two_memories(hub, two_agents):
    a, b = two_agents
    say(hub, a, 1, "部署脚本要先跑迁移，再重启 worker，回滚时保留旧镜像", [
        ("部署脚本先跑数据库迁移", "先跑迁移", []), ("部署回滚时保留旧镜像", "保留旧镜像", [])])
    hub.runtime.set_config("settings", {"recall": {"gate_enabled": False}})
    context = hub.hook_recall(b, "s9", "部署脚本迁移和回滚镜像怎么处理")["context"]
    assert context.count("· 原话") == 1

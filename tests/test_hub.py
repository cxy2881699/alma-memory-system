from __future__ import annotations

import json
import subprocess

from memhub.models import MemoryStatus


def git_log(hub, *args: str) -> str:
    return subprocess.run(["git", "log", *args], cwd=hub.repository.root, text=True, capture_output=True, check=True).stdout


def test_agent_identity_is_agent_at_device_and_idempotent(hub):
    first = hub.register_agent("Claude Code", "claude")
    again = hub.register_agent("claude code", "claude")
    other = hub.register_agent("codex", "codex")
    assert first["agent_id"] == "claude-code@macmini"
    assert again["agent_id"] == first["agent_id"] and again["token"] == first["token"]
    assert other["agent_id"] == "codex@macmini" and other["token"] != first["token"]
    config = json.loads((hub.home / "agents" / "claude-code.json").read_text())
    assert config["agent_id"] == "claude-code@macmini" and config["kind"] == "claude"
    assert hub.authenticate(first["token"]).agent_id == "claude-code@macmini"


def test_shared_memory_reaches_another_agent(hub, two_agents):
    a, b = two_agents
    hub.remember(a, "支付方案使用 Polar，因为它支持中国卖家", scope="user")
    result = hub.recall(b, "我们的支付方案是什么")
    assert result["items"] and "Polar" in result["items"][0]["memory"]["content"]
    assert result["items"][0]["memory"]["source_agent"] == "claude-code@macmini"


def test_private_space_is_isolated(hub, two_agents):
    a, b = two_agents
    hub.remember(a, "PRIVATEUNIQUETOKEN 只给自己看", space=f"agent/{a}/private")
    assert hub.recall(a, "PRIVATEUNIQUETOKEN")["items"]
    assert not hub.recall(b, "PRIVATEUNIQUETOKEN")["items"]


def test_projects_are_isolated_by_folder(hub, two_agents):
    a, b = two_agents
    shop, blog = hub.os_home / "work" / "shop", hub.os_home / "work" / "blog"
    shop.mkdir(parents=True)
    blog.mkdir(parents=True)
    hub.remember(a, "数据库使用 PostgreSQL 16", cwd=str(shop))
    assert hub.recall(b, "数据库", cwd=str(shop))["items"]
    assert not hub.recall(b, "数据库", cwd=str(blog))["items"]
    (shop / "src").mkdir()
    assert hub.recall(b, "数据库", cwd=str(shop / "src"))["items"]
    projects = {p.name: p for p in hub.repository.list_projects()}
    assert {"shop", "blog"} <= set(projects)


def test_project_marker_file_and_manual_merge(hub, two_agents):
    a, b = two_agents
    laptop, desktop = hub.os_home / "laptop" / "app", hub.os_home / "desktop" / "app-copy"
    laptop.mkdir(parents=True)
    desktop.mkdir(parents=True)
    (laptop / ".agent-memory.json").write_text(json.dumps({"project": "my-app"}))
    hub.remember(a, "前端使用 Next.js 15", cwd=str(laptop))
    project = hub.projects.resolve(str(laptop))
    assert project.name == "my-app"
    hub.projects.merge_alias(project.project_id, str(desktop))
    assert hub.recall(b, "前端", cwd=str(desktop))["items"]


def test_remember_twice_supports_instead_of_duplicating(hub, two_agents):
    a, b = two_agents
    hub.remember(a, "提交前必须运行 pnpm test", scope="user")
    hub.remember(b, "提交前必须运行 pnpm test", scope="user")
    memories = [m for m in hub.repository.list_memories() if "pnpm" in m.content]
    assert len(memories) == 1
    assert len(memories[0].evidence) == 2
    assert memories[0].revision == 2


def test_deprecate_keeps_history_and_undo_survives_rebuild(hub, two_agents):
    a, b = two_agents
    commit = hub.remember(a, "部署平台是 Fly.io", scope="user")
    memory_id = commit["memory_ids"][0]
    hub.deprecate(memory_id)
    assert not hub.recall(b, "部署平台")["items"]
    stored = hub.repository.get_memory(memory_id)
    assert stored.status == MemoryStatus.deprecated and stored.content == "部署平台是 Fly.io"
    hub.undo(memory_id)
    assert hub.recall(b, "部署平台")["items"]
    hub.rebuild()
    assert hub.recall(b, "部署平台")["items"]
    assert [r.revision for r in hub.repository.list_revisions(memory_id)] == [1, 2, 3]


def test_correction_creates_new_revision(hub, two_agents):
    a, b = two_agents
    memory_id = hub.remember(a, "生产数据库是 MySQL", scope="user")["memory_ids"][0]
    hub.correct(memory_id, "生产数据库是 PostgreSQL 16")
    items = hub.recall(b, "生产数据库")["items"]
    assert items[0]["memory"]["content"] == "生产数据库是 PostgreSQL 16"
    assert [r.memory.content for r in hub.repository.list_revisions(memory_id)] == ["生产数据库是 MySQL", "生产数据库是 PostgreSQL 16"]


def test_git_history_records_which_agent_changed_what(hub, two_agents):
    a, _ = two_agents
    hub.remember(a, "用户喜欢简短的回答", scope="user")
    log = git_log(hub, "--format=%an|%s|%b")
    assert "claude-code@macmini|显式记忆" in log
    assert "Memories: mem_" in log
    assert "claude-code@macmini" in git_log(hub, "--author=claude-code@macmini", "--format=%an")


def test_status_reports_needs_model_without_network(hub, two_agents):
    status = hub.status()
    assert status["ready"] == "needs_model"
    assert status["device_name"] == "macmini"
    assert status["sync"]["state"] == "not_configured"
    assert status["agents"] == 2


def test_history_window_excludes_current_turn_and_is_bounded(hub, two_agents):
    _, b = two_agents
    for i in range(1, 8):
        hub.hook_recall(b, "s", f"第{i}轮问题")
    def prompts(limit):
        return [row["prompt"] for row in hub.runtime.get_session_prompt_history(b, "s", limit)]

    assert prompts(3) == ["第5轮问题", "第6轮问题", "第7轮问题"]
    assert prompts(10) == [f"第{i}轮问题" for i in range(3, 8)]  # keep_turns=5
    assert hub.runtime.get_session_prompt_history(b, "other", 3) == []
    assert hub.runtime.get_session_prompt_history(b, "", 3) == []


def test_route_model_points_a_purpose_at_an_existing_provider(hub):
    import pytest

    hub.runtime.set_config("model_providers", [{"id": "ark", "base_url": "https://ark.example/v1", "model": "m", "api_type": "openai"}])
    hub.route_model("rewrite_expand", "ark", "qwen3-8b-20250429")
    assert hub.runtime.get_config("model_purposes")["rewrite_expand"] == {"provider_id": "ark", "model": "qwen3-8b-20250429"}
    assert hub.gateway.configured("rewrite_expand")
    with pytest.raises(ValueError):
        hub.route_model("rewrite_expand", "missing", "m")
    with pytest.raises(ValueError):
        hub.route_model("nonsense", "ark", "m")

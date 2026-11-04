from __future__ import annotations

import json
import threading
import time

from fastapi.testclient import TestClient

from memhub.app import create_app
from memhub.models import SourceEvent, utcnow


def test_secrets_never_reach_the_memory_repository(hub, two_agents):
    a, _ = two_agents
    key = "sk-proj-abcdefghijklmnopqrstuvwxyz123456"
    hub.cognition.ingest_many([SourceEvent(
        event_id="evt_secret", agent_id=a, session_id="s", occurred_at=utcnow(),
        user_text=f"用这个 key 调试：{key}", assistant_text=f"export OPENAI_API_KEY={key}",
        tools=[{"name": "Bash", "summary": f"curl -H 'Authorization: Bearer {key}'"}])], author=a)
    for path in hub.repository.root.rglob("*.json"):
        assert key not in path.read_text(encoding="utf-8"), path
    assert "[REDACTED]" in hub.repository.get_event("evt_secret").user_text


def test_privacy_marker_turns_capture_off_or_local(hub, two_agents, tmp_path):
    a, _ = two_agents
    secret_dir, local_dir = hub.os_home / "client-x", hub.os_home / "diary"
    secret_dir.mkdir()
    local_dir.mkdir()
    (secret_dir / ".agent-memory.json").write_text(json.dumps({"privacy": "off"}))
    (local_dir / ".agent-memory.json").write_text(json.dumps({"privacy": "local"}))
    turns = [{"native_turn_id": "1", "user_text": "客户的合同细节", "assistant_text": "好"}]
    assert hub.capture_turns(a, "s1", turns, str(secret_dir))["items"][0]["status"] == "rejected"
    assert hub.capture_turns(a, "s2", turns, str(local_dir))["items"][0]["status"] == "accepted"
    assert list((hub.repository.root / "private_events").rglob("*.json"))
    assert not list((hub.repository.root / "events").rglob("*.json"))
    assert ".gitignore" in {p.name for p in hub.repository.root.iterdir()}
    assert "private_events/" in (hub.repository.root / ".gitignore").read_text()


def test_write_lock_is_reentrant_and_exclusive(hub):
    lock = hub.repository.transaction()
    order: list[str] = []
    with lock:
        with lock:
            order.append("outer")

        def other():
            with hub.repository.transaction():
                order.append("other")

        thread = threading.Thread(target=other)
        thread.start()
        time.sleep(0.2)
        order.append("still-outer")
    thread.join(timeout=5)
    assert order == ["outer", "still-outer", "other"]


def test_admin_api_rejects_foreign_host_headers(tmp_path):
    with TestClient(create_app(tmp_path / "home", worker=False)) as api:
        assert api.get("/v1/status").status_code == 200
        assert api.get("/v1/status", headers={"Host": "evil.example.com"}).status_code == 403
        assert api.get("/v1/status", headers={"Host": "127.0.0.1:8787"}).status_code == 200
        assert api.get("/health", headers={"Host": "evil.example.com"}).status_code == 200
        token = (tmp_path / "home" / "admin-token").read_text().strip()
        assert api.get("/v1/status", headers={"Host": "evil.example.com", "X-Admin-Token": token}).status_code == 200


def test_index_from_an_older_version_is_rebuilt(tmp_path):
    import sqlite3

    from memhub.hub import MemoryHub

    home = tmp_path / "old-home"
    home.mkdir()
    old = sqlite3.connect(home / "index.db")
    old.execute("CREATE TABLE events(event_id TEXT, revision INTEGER, space TEXT, json TEXT)")
    old.execute("CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    old.execute("INSERT INTO metadata VALUES('index_generation','idx_old')")
    old.commit()
    old.close()
    hub = MemoryHub(home, os_home=tmp_path)
    try:
        hub.initialize()
        agent = hub.register_agent("cli", "cli")["agent_id"]
        hub.remember(agent, "升级后仍能写入和召回", scope="user")
        assert hub.recall(agent, "升级后")["items"]
        assert hub.index.generation != "idx_old"
    finally:
        hub.close()


def test_commits_outside_the_index_do_not_force_a_rebuild(hub, two_agents):
    a, _ = two_agents
    hub.remember(a, "水位测试：部署用 Fly.io", scope="user")
    generation = hub.index.generation
    hub.register_agent("cursor", "cursor")  # an agent file only; nothing in the index changed
    hub.initialize()
    assert hub.index.generation == generation and hub.index.watermark == hub.repository.head()
    hub.index.set_watermark("not-a-commit")
    hub.initialize()
    assert hub.index.generation != generation  # unknown watermark: rebuild to be safe


def test_failed_neo4j_connect_keeps_the_working_configuration(hub):
    import pytest

    hub.runtime.set_config("neo4j", {"mode": "native", "uri": "bolt://127.0.0.1:7687", "user": "neo4j", "database": "neo4j"})
    hub.runtime.set_secret("neo4j:password", "working-password")
    with pytest.raises(RuntimeError):
        hub.neo4j.connect("bolt://127.0.0.1:1", "neo4j", "typo")
    assert hub.neo4j.config["mode"] == "native"
    assert hub.runtime.get_secret("neo4j:password") == "working-password"


def test_two_devices_share_memory_through_one_remote(tmp_path):
    import subprocess

    from memhub.hub import MemoryHub

    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)

    def device(name: str) -> MemoryHub:
        hub = MemoryHub(tmp_path / name, os_home=tmp_path / f"{name}-os")
        hub.set_device_name(name)
        hub.initialize(remote=str(remote))
        return hub

    laptop = device("laptop")
    desktop = None
    try:
        a = laptop.register_agent("claude-code", "claude")["agent_id"]
        laptop.remember(a, "部署平台是 Fly.io", scope="user")
        assert laptop.sync()["state"] == "synced"

        # The desktop was set up independently (own init commit and agent) before joining.
        desktop = device("desktop")
        b = desktop.register_agent("codex", "codex")["agent_id"]
        joined = desktop.pull()
        # Its own agent identity is re-applied as one new commit that still has to be pushed.
        assert joined.get("joined") and joined["state"] == "pending" and joined["ahead"] == 1
        assert desktop.recall(b, "部署平台")["items"]
        assert (desktop.repository.root / "agents" / "codex@desktop.json").exists()
        desktop.remember(b, "数据库是 PostgreSQL 16", scope="user")
        assert desktop.sync()["state"] == "synced"

        assert laptop.pull()["changed"]
        assert laptop.recall(a, "数据库")["items"]
        assert laptop.repository.get_agent("codex@desktop") is not None
    finally:
        laptop.close()
        if desktop:
            desktop.close()


def test_prune_keeps_recent_bookkeeping(hub):
    hub.runtime.mark_delivered("agent|s", ["mem_1"])
    hub.runtime.put_pending_context("agent|s", "- x")
    hub.runtime.take_pending_context("agent|s")
    removed = hub.runtime.prune()
    assert removed["pending_context"] == 1
    assert hub.runtime.delivered_recently("agent|s", 3600) == {"mem_1"}


def test_doctor_flags_agents_whose_capture_stopped(hub, two_agents):
    a, b = two_agents
    names = {c["name"] for c in hub.diagnostics()["checks"]}
    assert f"agent:{a}" in names  # connected but never used yet
    hub.runtime.set_config("agent_activity", {a: {"recall": time.time(), "capture": time.time() - 3 * 86400},
                                               b: {"recall": time.time(), "capture": time.time()}})
    checks = {c["name"]: c for c in hub.diagnostics()["checks"]}
    assert "捕获钩子可能失效" in checks[f"agent:{a}"]["message"]
    assert f"agent:{b}" not in checks

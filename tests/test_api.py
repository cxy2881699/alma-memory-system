from __future__ import annotations

from fastapi.testclient import TestClient

from memhub.app import create_app


def client(tmp_path):
    return TestClient(create_app(tmp_path / "api-home", worker=False))


def register(api, name, kind="generic"):
    response = api.post("/v1/agents", json={"name": name, "kind": kind})
    assert response.status_code == 200, response.text
    data = response.json()
    return data["agent"]["agent_id"], {"Authorization": f"Bearer {data['token']}"}


def test_health_admin_and_memory_lifecycle(tmp_path):
    with client(tmp_path) as api:
        assert api.get("/health").json()["status"] == "ok"
        assert "Alma 记忆系统" in api.get("/admin").text
        _, a = register(api, "claude-code", "claude")
        _, b = register(api, "codex", "codex")
        remembered = api.post("/v1/remember", headers=a, json={"content": "API 共享记忆：支付用 Polar", "scope": "user"}).json()
        memory_id = remembered["memory_ids"][0]
        assert api.post("/v1/recall", headers=b, json={"query": "支付用哪家"}).json()["items"]
        detail = api.get(f"/v1/memories/{memory_id}").json()
        assert detail["revisions"] and detail["events"]
        conversations = api.get("/v1/activity/conversations").json()
        assert len(conversations["agents"]) == 2
        event_id = conversations["items"][0]["event_id"]
        assert api.get(f"/v1/events/{event_id}").json()["memories"][0]["id"] == memory_id
        assert api.get("/v1/activity/extractions").json()["items"][0]["memories"][0]["id"] == memory_id
        assert api.get("/v1/activity/recalls").json()["items"][0]["memories"][0]["id"] == memory_id
        graph = api.get("/v1/graph").json()
        assert sorted(n["kind"] for n in graph["nodes"]) == ["agent", "event", "memory"]
        assert sorted(l["type"] for l in graph["links"]) == ["captured", "extracted"]
        missing = api.post("/v1/repository/remote", json={"url": str(tmp_path / "no-such-repo")}).json()
        assert missing["ok"] is False and missing["error"]
        assert api.get("/v1/repository").json()["remote"].endswith("no-such-repo")
        corrected = api.post(f"/v1/memories/{memory_id}/correct", json={"content": "支付改用 Stripe", "base_revision": 1}).json()
        assert corrected["revision"] == 2
        api.post(f"/v1/memories/{memory_id}/deprecate", json={"reason": "测试"})
        assert api.post("/v1/recall", headers=b, json={"query": "支付 Stripe"}).json()["items"] == []
        assert api.post(f"/v1/memories/{memory_id}/undo").json()["memory"]["status"] == "active"
        assert api.post("/v1/rebuild").json()["generation"]
        status = api.get("/v1/status").json()
        assert status["ready"] == "needs_model" and status["agents"] == 2
        assert api.get("/v1/doctor").json()["status"] in ("ok", "warning")


def test_per_turn_hook_endpoints(tmp_path):
    with client(tmp_path) as api:
        _, a = register(api, "claude-code", "claude")
        _, cursor = register(api, "cursor", "cursor")
        api.post("/v1/remember", headers=a, json={"content": "UI 组件库使用 shadcn/ui", "scope": "user"})
        injected = api.post("/v1/hook/recall", headers=a, json={"session_id": "s", "prompt": "组件库用哪个"}).json()
        assert "shadcn/ui" in injected["context"]
        prepared = api.post("/v1/hook/recall", headers=cursor, json={"session_id": "c", "prompt": "组件库用哪个", "mode": "prepare"}).json()
        assert prepared["context"] == "" and prepared["prepared"]
        assert "shadcn/ui" in api.post("/v1/hook/mid", headers=cursor, json={"session_id": "c"}).json()["context"]
        turns = {"session_id": "t", "turns": [{"native_turn_id": "1", "user_text": "周报每周五发", "assistant_text": "好"}]}
        assert api.post("/v1/turns", headers=a, json=turns).json()["items"][0]["status"] == "accepted"
        assert api.post("/v1/hook/start", headers=a, json={"session_id": "s"}).json()["context"]


def test_agent_token_is_required(tmp_path):
    with client(tmp_path) as api:
        register(api, "claude-code")
        assert api.post("/v1/remember", json={"content": "x"}).status_code == 401
        assert api.post("/v1/remember", headers={"Authorization": "Bearer wrong"}, json={"content": "x"}).status_code == 401


def test_model_presets_and_isolated_selftest(tmp_path):
    with client(tmp_path) as api:
        before = api.get("/v1/status").json()["repository_head"]
        assert api.post("/v1/models/preset", json={"preset": "deepseek"}).status_code == 400  # needs a key
        response = api.post("/v1/models/preset", json={"preset": "deepseek", "api_key": "sk-not-in-response-123456"})
        assert response.status_code == 200 and "sk-not-in-response" not in response.text
        assert api.get("/v1/status").json()["ready"] == "ready"
        assert set(api.get("/v1/models").json()["presets"]) >= {"deepseek", "ollama", "claude-cli", "codex-cli"}
        selftest = api.post("/v1/selftest").json()
        assert selftest["status"] == "ok", selftest
        assert api.get("/v1/status").json()["repository_head"] == before


def test_admin_token_rotation_updates_file_and_secret_store(tmp_path):
    from memhub.runtime import RuntimeStore

    with client(tmp_path) as api:
        home = tmp_path / "api-home"
        old = (home / "admin-token").read_text(encoding="utf-8").strip()
        response = api.post("/v1/admin-token/rotate")
        assert response.status_code == 200, response.text
        new = response.json()["token"]
        assert new and new != old
        assert (home / "admin-token").read_text(encoding="utf-8").strip() == new
        store = RuntimeStore(home / "runtime.db")
        try:
            assert store.get_secret("admin_token") == new
        finally:
            store.close()


def test_text_only_capture_without_transcript_path(tmp_path):
    with client(tmp_path) as api:
        _, generic = register(api, "trae", "generic")
        response = api.post("/v1/hook/capture", headers=generic, json={
            "session_id": "trae-session",
            "cwd": str(tmp_path),
            "text_content": "这是 Trae Stop hook 提交的一段回复",
        })
        assert response.status_code == 200, response.text
        assert response.json()["items"][0]["status"] == "accepted"
        conversations = api.get("/v1/activity/conversations").json()
        assert any("Trae Stop hook" in (item.get("assistant_text") or "")
                   for item in conversations["items"])


def test_transcript_path_outside_allowlist_is_rejected(tmp_path):
    with client(tmp_path) as api:
        _, generic = register(api, "trae", "generic")
        response = api.post("/v1/hook/capture", headers=generic, json={
            "session_id": "s", "transcript_path": "/etc/passwd",
        })
        assert response.status_code == 403


def test_admin_token_rotation_is_local_only_even_with_the_valid_token(tmp_path):
    home = tmp_path / "api-home"
    app = create_app(home, worker=False)
    old = (home / "admin-token").read_text(encoding="utf-8").strip()
    # A leaked token must not let a remote client rotate it and lock the real user out.
    with TestClient(app, client=("203.0.113.9", 50000)) as remote:
        response = remote.post("/v1/admin-token/rotate", headers={"X-Admin-Token": old})
        assert response.status_code == 403
    assert (home / "admin-token").read_text(encoding="utf-8").strip() == old

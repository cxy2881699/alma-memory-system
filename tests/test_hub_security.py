from __future__ import annotations

import json
from datetime import datetime

import pytest

import memhub.hub as hub_module
from memhub.cli import configured_port
from memhub.models import Evidence, Memory, SourceEvent, utcnow


def test_setup_port_is_persisted_before_agent_config_generation(tmp_path):
    from memhub.cli import main

    home = tmp_path / "hub-home"
    assert main(["--home", str(home), "setup", "--yes", "--port", "9917", "--agents", "none", "--no-start"]) == 0
    assert main(["--home", str(home), "connect", "generic", "--name", "custom-port"]) == 0

    config = json.loads((home / "agents" / "custom-port.json").read_text(encoding="utf-8"))
    assert config["hub_url"] == "http://127.0.0.1:9917"
    assert configured_port(home) == 9917


@pytest.mark.parametrize("contents", ["", "{not-valid-json"])
def test_empty_or_unparseable_transcript_is_retryable(hub, monkeypatch, tmp_path, contents):
    agent_id = hub.register_agent("cursor-retry", "cursor")["agent_id"]
    transcript = tmp_path / "cursor.jsonl"
    transcript.write_text(contents, encoding="utf-8")
    monkeypatch.setitem(hub_module.PARSERS, "cursor", lambda path: None)

    assert hub.capture_transcript(agent_id, str(transcript))["reason"] == "empty"
    state = hub.runtime.transcript_state(str(transcript))
    assert state["sent"] == 0 and not state["skip"]

    monkeypatch.setitem(hub_module.PARSERS, "cursor", lambda path: {
        "mtime": 1.0,
        "session": "retry-session",
        "cwd": "",
        "turns": [{"user": "now readable", "final": ["captured"], "complete": True}],
    })
    assert hub.capture_transcript(agent_id, str(transcript))["accepted"] == 1
    assert hub.runtime.transcript_state(str(transcript))["sent"] == 1


def test_prepared_cursor_memory_is_delivered_only_by_mid(hub, two_agents):
    source, cursor = two_agents
    hub.remember(source, "Cursor delivery uses a unique Polar token", scope="user")
    key = f"{cursor}|cursor-session"

    prepared = hub.hook_recall(cursor, "cursor-session", "unique Polar token", mode="prepare")

    assert prepared["prepared"] and prepared["memory_ids"]
    assert not hub.runtime.delivered_recently(key, 3600)
    assert hub.runtime.recent_deliveries() == []

    injected = hub.hook_mid(cursor, "cursor-session")

    assert prepared["memory_ids"][0] in injected["context"]
    assert injected["memory_ids"] == prepared["memory_ids"]
    assert hub.runtime.delivered_recently(key, 3600) == set(prepared["memory_ids"])
    assert len(hub.runtime.recent_deliveries()) == 1


@pytest.mark.asyncio
async def test_daily_marker_waits_for_successful_consolidation(hub, monkeypatch):
    hub.runtime.set_config("settings", {"consolidate": {"hour": 0}})
    today = datetime.now().date().isoformat()

    async def fail():
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(hub, "consolidate", fail)
    failed = await hub.maintenance()
    assert failed["consolidate"]["status"] == "error"
    assert hub.runtime.get_config("last_daily", "") != today

    async def skipped():
        return {"status": "skipped", "reason": "no_model"}

    monkeypatch.setattr(hub, "consolidate", skipped)
    await hub.maintenance()
    assert hub.runtime.get_config("last_daily", "") != today

    async def succeed():
        return {"status": "ok"}

    monkeypatch.setattr(hub, "consolidate", succeed)
    await hub.maintenance()
    assert hub.runtime.get_config("last_daily", "") == today


def _indexed_event(hub, agent_id: str, event_id: str, turn_index: int, *, space: str,
                   project_id: str, privacy_mode: str, text: str) -> SourceEvent:
    event = SourceEvent(
        event_id=event_id,
        agent_id=agent_id,
        session_id="shared-session",
        turn_index=turn_index,
        space=space,
        project_id=project_id,
        privacy_mode=privacy_mode,
        occurred_at=utcnow(),
        user_text=text,
    )
    hub.index.upsert_event(event)
    return event


def test_previous_extraction_context_stays_in_scope_and_excludes_local_only(hub):
    agent_id = "agent@device"
    public = _indexed_event(
        hub, agent_id, "public-context", 0, space="project/a", project_id="a",
        privacy_mode="normal", text="public context",
    )
    _indexed_event(
        hub, agent_id, "private-context", 1, space="project/a", project_id="a",
        privacy_mode="local_only", text="private context",
    )
    _indexed_event(
        hub, agent_id, "other-project", 2, space="project/b", project_id="b",
        privacy_mode="normal", text="other project context",
    )
    _indexed_event(
        hub, agent_id, "mismatched-space", 3, space="user/shared", project_id="a",
        privacy_mode="normal", text="mismatched space context",
    )
    current = _indexed_event(
        hub, agent_id, "current", 4, space="project/a", project_id="a",
        privacy_mode="normal", text="current turn",
    )

    previous = hub.index.previous_event(current)

    assert previous is not None
    assert previous.event_id == public.event_id
    assert previous.user_text == "public context"


def test_deep_evidence_rechecks_project_visibility_and_deprecation(hub, two_agents):
    source, caller = two_agents
    project_a_dir = hub.os_home / "work" / "project-a"
    project_b_dir = hub.os_home / "work" / "project-b"
    project_a_dir.mkdir(parents=True)
    project_b_dir.mkdir(parents=True)
    project_a = hub.projects.resolve(str(project_a_dir))
    hub.projects.resolve(str(project_b_dir))
    secret = "PROJECT-ONLY-RAW-SECRET"
    event = SourceEvent(
        event_id="project-private-evidence",
        agent_id=source,
        session_id="source-session",
        space=project_a.space,
        project_id=project_a.project_id,
        occurred_at=utcnow(),
        user_text=secret,
    )
    hub.cognition.ingest_many([event], author=source)
    memory = Memory(
        id="mem_shared_with_project_evidence",
        content="shared evidence summary",
        space="user/shared",
        source_agent=source,
        evidence=[Evidence(
            event_id=event.event_id,
            revision=event.revision,
            role="user",
            quote=secret,
        )],
    )
    hub.repository.put_memory(memory)
    hub.index.upsert_memory(memory)

    other_project = hub.hook_recall(
        caller, "other-project", "shared evidence 原文", cwd=str(project_b_dir),
    )
    assert "shared evidence summary" in other_project["context"]
    assert secret not in other_project["context"]
    assert "原始对话" not in other_project["context"]

    same_project = hub.hook_recall(
        caller, "same-project", "shared evidence 原文", cwd=str(project_a_dir),
    )
    assert secret in same_project["context"]

    hub.index.mark_event_deprecated(event.event_id)
    deprecated = hub.hook_recall(
        caller, "deprecated-source", "shared evidence 原文", cwd=str(project_a_dir),
    )
    assert "shared evidence summary" in deprecated["context"]
    assert secret not in deprecated["context"]
    assert "原始对话" not in deprecated["context"]


def test_admin_token_cli_rotates_when_hub_is_not_running(tmp_path, monkeypatch, capsys):
    import memhub.cli as cli

    monkeypatch.setattr(cli, "health", lambda port: None)
    home = tmp_path / "hub-home"
    assert cli.main(["--home", str(home), "--json", "admin-token", "rotate"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rotated" and payload["applied"] == "next_start"
    assert (home / "admin-token").read_text(encoding="utf-8").strip() == payload["token"]


def test_hook_capture_falls_back_to_text_when_transcript_is_absent(tmp_path, monkeypatch):
    import memhub.hook as hook

    home = tmp_path / "hub-home"
    (home / "agents").mkdir(parents=True)
    (home / "agents" / "trae.json").write_text(json.dumps({
        "agent_id": "trae@device", "agent_name": "trae", "kind": "generic",
        "token": "mem_test", "hub_url": "http://127.0.0.1:8787",
    }), encoding="utf-8")
    sent = {}

    def fake_post(url, token, body, timeout):
        sent.update(body)
        return {"items": [{"status": "accepted"}]}

    monkeypatch.setattr(hook, "_post", fake_post)
    result = hook.run("capture", "trae", home, json.dumps({
        "session_id": "s1", "cwd": str(tmp_path), "text_content": "only text",
        "last_assistant_message": "assistant reply",
    }))

    assert sent["transcript_path"] == ""
    assert sent["user_text"] == ""
    assert sent["assistant_text"] == "assistant reply"
    assert sent["text_content"] == "only text"
    assert result is None

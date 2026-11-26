from __future__ import annotations

import json
from pathlib import Path


def write_claude_transcript(path: Path, cwd: str, turns: list[tuple[str, str]]) -> None:
    lines = []
    for i, (user, assistant) in enumerate(turns):
        lines.append({"type": "user", "sessionId": "claude-s1", "cwd": cwd, "uuid": f"u{i}",
                      "timestamp": "2026-11-03T01:00:00Z", "message": {"role": "user", "content": user}})
        lines.append({"type": "assistant", "message": {"content": [
            {"type": "text", "text": assistant},
            {"type": "tool_use", "name": "Bash", "input": {"command": "pnpm test"}}]}})
    path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8")


def test_claude_stop_hook_captures_each_turn_once(hub, two_agents, project_dir, tmp_path):
    a, _ = two_agents
    transcript = tmp_path / "claude.jsonl"
    write_claude_transcript(transcript, project_dir, [("支付就用 Polar", "好的，已经接入 Polar。")])
    first = hub.capture_transcript(a, str(transcript))
    assert first == {"accepted": 1, "project": "shop"}
    assert hub.capture_transcript(a, str(transcript))["accepted"] == 0
    write_claude_transcript(transcript, project_dir, [("支付就用 Polar", "好的，已经接入 Polar。"), ("再加上退款", "退款已完成。")])
    assert hub.capture_transcript(a, str(transcript))["accepted"] == 1
    events = hub.repository.list_events()
    assert [e.user_text for e in events] == ["支付就用 Polar", "再加上退款"]
    assert events[0].assistant_text == "好的，已经接入 Polar。" and events[0].tools[0]["name"] == "Bash"
    assert events[0].space.startswith("project/") and events[0].agent_id == "claude-code@macmini"


def test_injected_memory_is_not_captured_back(hub, two_agents, project_dir, tmp_path):
    a, _ = two_agents
    transcript = tmp_path / "claude.jsonl"
    write_claude_transcript(transcript, project_dir, [("<memory_context>\n- 旧记忆\n</memory_context>\n今天修 bug", "好的")])
    hub.capture_transcript(a, str(transcript))
    assert hub.repository.list_events()[0].user_text == "今天修 bug"


def test_spooled_capture_is_replayed_when_hub_comes_back(hub, two_agents, project_dir, tmp_path):
    a, _ = two_agents
    transcript = tmp_path / "claude.jsonl"
    write_claude_transcript(transcript, project_dir, [("记住部署用 Fly.io", "好的")])
    spool = hub.home / "spool"
    spool.mkdir()
    (spool / "1.json").write_text(json.dumps({"agent_id": a, "action": "capture", "body": {
        "session_id": "claude-s1", "transcript_path": str(transcript), "cwd": project_dir}}), encoding="utf-8")
    assert hub.flush_spool() == 1
    assert not list(spool.glob("*.json"))
    assert len(hub.repository.list_events()) == 1


def test_unparseable_transcript_falls_back_to_hook_text(hub, two_agents, project_dir, tmp_path):
    _, codex = two_agents
    transcript = tmp_path / "unknown-format.jsonl"
    transcript.write_text("\n".join(json.dumps(x) for x in [
        {"type": "session_meta", "payload": {"id": "codex-s1", "cwd": project_dir}},
        {"type": "brand_new_event", "payload": {"text": "未来版本的新格式"}},
    ]) + "\n", encoding="utf-8")
    # Without a remembered prompt there is nothing to pair the final answer with.
    assert hub.capture_transcript(codex, str(transcript), "codex-s1", project_dir, "最终回答")["accepted"] == 0
    hub.hook_recall(codex, "codex-s1", "这个问题怎么解决", project_dir)
    result = hub.capture_transcript(codex, str(transcript), "codex-s1", project_dir, "最终回答")
    assert result["accepted"] == 1 and result["reason"] == "text_fallback"
    events = hub.repository.list_events()
    assert events[0].user_text == "这个问题怎么解决" and events[0].assistant_text == "最终回答"
    # The same Stop hook firing again must not duplicate the turn.
    assert hub.capture_transcript(codex, str(transcript), "codex-s1", project_dir, "最终回答")["accepted"] == 0


def test_cursor_recall_is_prepared_then_delivered_on_tool_use(hub):
    cursor = hub.register_agent("cursor", "cursor")["agent_id"]
    hub.remember(cursor, "UI 组件库使用 shadcn/ui", scope="user")
    prepared = hub.hook_recall(cursor, "conv-1", "组件库用哪个", mode="prepare")
    assert prepared["context"] == "" and prepared["prepared"] is True
    delivered = hub.hook_mid(cursor, "conv-1")
    assert "shadcn/ui" in delivered["context"]
    assert hub.hook_mid(cursor, "conv-1")["context"] == ""


def test_plugin_turns_endpoint_and_duplicate_turns(hub, project_dir):
    claw = hub.register_agent("openclaw", "openclaw")["agent_id"]
    turns = [{"native_turn_id": "t1", "user_text": "周报每周五发", "assistant_text": "记下了", "tools": []}]
    first = hub.capture_turns(claw, "oc-session", turns, project_dir)
    again = hub.capture_turns(claw, "oc-session", turns, project_dir)
    assert first["items"][0]["status"] == "accepted" and again["items"][0]["status"] == "duplicate"


def test_session_start_reminds_once_a_day_when_no_model(hub, two_agents):
    a, _ = two_agents
    first = hub.hook_start(a, "s1")
    assert "mem setup" in first["context"]
    assert hub.hook_start(a, "s2")["context"] == ""


def test_old_sessions_are_skipped_when_connecting(hub, tmp_path):
    projects = hub.os_home / ".claude/projects/p"
    projects.mkdir(parents=True)
    write_claude_transcript(projects / "old.jsonl", str(tmp_path), [("很久以前的对话", "好的")])
    agent = hub.register_agent("claude-code", "claude")["agent_id"]
    assert hub.mark_existing_transcripts(agent) == 1
    assert hub.scan_transcripts() == 0
    assert hub.repository.list_events() == []

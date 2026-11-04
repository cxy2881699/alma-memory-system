from __future__ import annotations

import json

import pytest

from memhub import hook
from memhub.integrations import MARK, configure


def test_claude_hooks_are_added_once_and_user_hooks_are_kept(tmp_path):
    os_home, hub_home = tmp_path / "home", tmp_path / "hub"
    settings = os_home / ".claude/settings.json"
    settings.parent.mkdir(parents=True)
    mine = {"type": "command", "command": "echo mine"}
    settings.write_text(json.dumps({"model": "opus", "hooks": {"Stop": [{"hooks": [mine]}]}}))

    configure("claude", "claude-code", hub_home, os_home)
    configure("claude", "claude-code", hub_home, os_home)
    doc = json.loads(settings.read_text())
    assert doc["model"] == "opus"
    assert mine in [h for g in doc["hooks"]["Stop"] for h in g["hooks"]]
    ours = [h["command"] for groups in doc["hooks"].values() for g in groups for h in g["hooks"] if MARK in h["command"]]
    assert len(ours) == 4
    assert any("recall --agent claude-code" in c for c in ours)

    result = configure("claude", "claude-code", hub_home, os_home, remove=True)
    doc = json.loads(settings.read_text())
    assert doc["hooks"] == {"Stop": [{"hooks": [mine]}]}
    assert list((hub_home / "config-backups").iterdir()) and result["backup"]


def test_cursor_and_codex_use_their_own_formats(tmp_path):
    os_home, hub_home = tmp_path / "home", tmp_path / "hub"
    configure("cursor", "cursor", hub_home, os_home)
    cursor = json.loads((os_home / ".cursor/hooks.json").read_text())
    assert cursor["version"] == 1
    assert set(cursor["hooks"]) == {"beforeSubmitPrompt", "postToolUse", "sessionStart", "stop"}
    assert "--agent cursor" in cursor["hooks"]["stop"][0]["command"]

    codex_home = tmp_path / "codex"
    result = configure("codex", "codex", hub_home, os_home, codex_home=str(codex_home))
    codex = json.loads((codex_home / "hooks.json").read_text())
    assert codex["hooks"]["PostToolUse"][0]["matcher"] == "Bash"
    assert any("/hooks" in note for note in result["notes"])


def test_dsh_gets_claude_style_hook_file_and_capture_plugin(tmp_path):
    hub_home = tmp_path / "hub"
    result = configure("dsh", "dsh", hub_home, tmp_path / "home")
    hooks = json.loads((hub_home / "integrations/dsh-hooks.json").read_text())
    assert set(hooks["hooks"]) == {"UserPromptSubmit", "PostToolUse", "SessionStart"}
    assert (hub_home / "plugins/dsh/index.js").is_file()
    assert "cordis.patch.yml" in result["notes"][0]


def write_agent(home, name, kind):
    (home / "agents").mkdir(parents=True, exist_ok=True)
    (home / "agents" / f"{name}.json").write_text(json.dumps({"agent_id": f"{name}@mac", "kind": kind, "token": "t", "hub_url": "http://x"}))


def test_hook_client_renders_each_harness_format(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(hook, "_post", lambda url, token, body, timeout: calls.append((url, body)) or {"context": "<memory_context>x</memory_context>"})
    write_agent(tmp_path, "claude-code", "claude")
    write_agent(tmp_path, "cursor", "cursor")
    write_agent(tmp_path, "codex", "codex")

    out = hook.run("recall", "claude-code", tmp_path, json.dumps({"session_id": "s", "prompt": "hi", "cwd": "/p"}))
    assert out == {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "<memory_context>x</memory_context>"}}
    assert calls[-1][1] == {"session_id": "s", "prompt": "hi", "cwd": "/p", "mode": "inject"}

    out = hook.run("recall", "cursor", tmp_path, json.dumps({"conversation_id": "c", "prompt": "hi", "workspace_roots": ["/w"]}))
    assert out == {"continue": True} and calls[-1][1]["mode"] == "prepare" and calls[-1][1]["cwd"] == "/w"
    assert hook.run("mid", "cursor", tmp_path, json.dumps({"conversation_id": "c"})) == {"additional_context": "<memory_context>x</memory_context>"}

    assert hook.run("capture", "codex", tmp_path, json.dumps({"session_id": "s", "transcript_path": "/t.jsonl"})) == {}
    assert calls[-1][0].endswith("/v1/hook/capture")
    # Cursor also fires ~/.claude hooks; the Claude adapter must stay quiet there.
    assert hook.run("recall", "claude-code", tmp_path, json.dumps({"prompt": "hi", "session_id": "s", "cursor_version": "2"})) is None


def test_hook_client_spools_capture_when_hub_is_down(tmp_path, monkeypatch):
    def down(*args, **kwargs):
        raise ConnectionRefusedError()

    monkeypatch.setattr(hook, "_post", down)
    write_agent(tmp_path, "claude-code", "claude")
    hook.run("capture", "claude-code", tmp_path, json.dumps({"session_id": "s", "transcript_path": "/t.jsonl", "cwd": "/p"}))
    spooled = list((tmp_path / "spool").glob("*.json"))
    assert len(spooled) == 1
    assert json.loads(spooled[0].read_text())["body"]["transcript_path"] == "/t.jsonl"


def test_hook_client_never_fails_the_agent(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(hook, "_post", lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    write_agent(tmp_path, "cursor", "cursor")
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps({"conversation_id": "c", "prompt": "hi"})))
    assert hook.main(["recall", "--agent", "cursor", "--home", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"continue": True}


def test_disabled_flag_skips_everything(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MEMHUB_DISABLE", "1")
    monkeypatch.setattr(hook, "_post", lambda *a, **k: pytest.fail("must not call the hub"))
    write_agent(tmp_path, "claude-code", "claude")
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("{}"))
    assert hook.main(["recall", "--agent", "claude-code", "--home", str(tmp_path)]) == 0
    assert capsys.readouterr().out == ""

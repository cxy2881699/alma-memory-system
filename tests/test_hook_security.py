from __future__ import annotations

import json
import os
import shlex
import signal
import stat
import sys
from pathlib import Path

import pytest

from memhub import hook, model_gateway, projects
from memhub.integrations import MARK, configure
from memhub.model_gateway import REDACTED, ModelGateway, ModelGatewayHTTPError, redact_data, redact_text
from memhub.runtime import RuntimeStore
from memhub.transcripts import parse_cursor


def test_redaction_handles_json_fields_and_opaque_secret_values():
    raw = json.dumps({
        "api_key": "opaque-without-a-known-prefix",
        "password": "two words",
        "message": "ordinary api keys are discussed here",
    })
    redacted = json.loads(redact_text(raw))
    assert redacted == {
        "api_key": REDACTED,
        "password": REDACTED,
        "message": "ordinary api keys are discussed here",
    }

    data = redact_data({
        "apiKey": "another-opaque-value",
        "nested": {"client_secret": "opaque", "token_count": 12},
        "key": "not-secret-on-its-own",
        "message": "leave normal content intact",
    })
    assert data == {
        "apiKey": REDACTED,
        "nested": {"client_secret": REDACTED, "token_count": 12},
        "key": "not-secret-on-its-own",
        "message": "leave normal content intact",
    }


@pytest.mark.parametrize("contents", ["{not-json", "[]", '{"privacy": {"mode": "off"}}', '{"privacy": "unknown"}'])
def test_bad_privacy_markers_fail_closed(hub, contents):
    project = hub.os_home / "work" / "private"
    project.mkdir(parents=True)
    (project / projects.MARKER).write_text(contents, encoding="utf-8")
    assert hub.projects.privacy(str(project)) == "incognito"


def test_unreadable_privacy_marker_fails_closed(hub, monkeypatch):
    project = hub.os_home / "work" / "private"
    project.mkdir(parents=True)
    marker = project / projects.MARKER
    marker.write_text('{"privacy": "normal"}', encoding="utf-8")
    original = Path.read_text

    def deny_marker(path, *args, **kwargs):
        if path == marker:
            raise OSError("unreadable")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_marker)
    assert hub.projects.privacy(str(project)) == "incognito"


@pytest.mark.parametrize("remote, expected", [
    ("HTTPS://user:pass@GitHub.COM/Org/Repo.git?access_token=Secret#fragment", "https://github.com/Org/Repo"),
    ("git@GitHub.COM:Org/Repo.git", "ssh://github.com/Org/Repo"),
    ("/Volumes/Work/Org/Repo.git", "/Volumes/Work/Org/Repo"),
])
def test_remote_normalization_preserves_path_case_and_drops_credentials(remote, expected):
    assert projects.normalize_remote(remote) == expected


def test_cursor_fallback_transcript_recovers_workspace_from_path(tmp_path):
    transcript = tmp_path / ".cursor/projects/Users-alice-Shop/agent-transcripts/session.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("\n".join([
        json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "<user_query>hello</user_query>"}]}}),
        json.dumps({"role": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}}),
        json.dumps({"type": "turn_ended"}),
    ]), encoding="utf-8")

    parsed = parse_cursor(str(transcript))
    assert parsed is not None
    assert parsed["cwd"] == str(Path("/Users/alice/Shop"))


def test_cursor_transcript_prefers_explicit_workspace(tmp_path):
    transcript = tmp_path / ".cursor/projects/wrong-fallback/agent-transcripts/session.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({
        "role": "user", "cwd": "/Users/alice/ActualProject",
        "message": {"content": [{"type": "text", "text": "<user_query>hello</user_query>"}]},
    }), encoding="utf-8")
    parsed = parse_cursor(str(transcript))
    assert parsed is not None and parsed["cwd"] == "/Users/alice/ActualProject"


def test_spool_publishes_only_complete_files_atomically(tmp_path, monkeypatch):
    replacements = []
    real_replace = os.replace

    def checked_replace(source, destination):
        source, destination = Path(source), Path(destination)
        assert source.suffix == ".tmp"
        assert not destination.exists()
        assert json.loads(source.read_text(encoding="utf-8"))["body"]["cwd"] == "/project"
        replacements.append((source, destination))
        real_replace(source, destination)

    monkeypatch.setattr(hook.os, "replace", checked_replace)
    hook._spool(tmp_path, {"agent_id": "a@device"}, "capture", {"cwd": "/project"})

    assert len(replacements) == 1
    destination = replacements[0][1]
    assert json.loads(destination.read_text(encoding="utf-8"))["agent_id"] == "a@device"
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert not list((tmp_path / "spool").glob("*.tmp"))


def _commands(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "command" and isinstance(item, str):
                yield item
            else:
                yield from _commands(item)
    elif isinstance(value, list):
        for item in value:
            yield from _commands(item)


@pytest.mark.parametrize("harness, relative", [("claude", ".claude/settings.json"), ("cursor", ".cursor/hooks.json")])
def test_hook_changes_are_agent_scoped_and_preserve_config_mode(tmp_path, harness, relative):
    os_home, hub_home = tmp_path / "home", tmp_path / "hub"
    path = os_home / relative
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"unrelated": "keep", "hooks": {"Stop" if harness == "claude" else "stop": [
        {"hooks": [{"type": "command", "command": "echo mine"}]} if harness == "claude" else {"command": "echo mine"}
    ]}}), encoding="utf-8")
    path.chmod(0o640)

    configure(harness, "agent-one", hub_home, os_home)
    configure(harness, "agent-two", hub_home, os_home)
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert len([command for command in _commands(doc) if MARK in command]) == 8

    configure(harness, "agent-one", hub_home, os_home, remove=True)
    doc = json.loads(path.read_text(encoding="utf-8"))
    managed = [command for command in _commands(doc) if MARK in command]
    assert len(managed) == 4
    assert all(shlex.split(command)[shlex.split(command).index("--agent") + 1] == "agent-two" for command in managed)
    assert "echo mine" in list(_commands(doc))
    assert doc["unrelated"] == "keep"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_project_cache_refreshes_when_marker_changes(hub):
    project = hub.os_home / "work" / "shop"
    project.mkdir(parents=True)
    marker = project / projects.MARKER
    marker.write_text(json.dumps({"project_id": "first", "project": "First"}), encoding="utf-8")
    assert hub.projects.resolve(str(project)).project_id == "first"

    marker.write_text(json.dumps({"project_id": "second", "project": "Second"}), encoding="utf-8")
    resolved = hub.projects.resolve(str(project))
    assert resolved.project_id == "second" and resolved.name == "Second"


def test_project_cache_refreshes_when_git_remote_changes(hub, monkeypatch):
    project = hub.os_home / "work" / "shop"
    project.mkdir(parents=True)
    remote = ["https://github.com/Org/First.git"]

    def fake_git(cwd, *args):
        if args == ("rev-parse", "--show-toplevel"):
            return str(project)
        if args == ("config", "--get", "remote.origin.url"):
            return remote[0]
        return ""

    monkeypatch.setattr(projects, "_git", fake_git)
    first = hub.projects.resolve(str(project))
    remote[0] = "https://github.com/Org/Second.git"
    second = hub.projects.resolve(str(project))
    assert first.project_id != second.project_id
    assert second.remotes == ["https://github.com/Org/Second"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group semantics")
@pytest.mark.asyncio
async def test_cli_timeout_kills_process_group_and_reaps_child(tmp_path, monkeypatch):
    runtime = RuntimeStore(tmp_path / "runtime.db")
    pid_file = tmp_path / "pid"
    script = (
        "import os,pathlib,sys,time; "
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); "
        "time.sleep(60)"
    )
    runtime.set_config("model_providers", [{
        "id": "slow", "api_type": "cli", "command": [sys.executable, "-c", script, str(pid_file)],
    }])
    runtime.set_config("model_purposes", {"extract": {"provider_id": "slow"}})
    killed_groups = []
    real_killpg = os.killpg

    def checked_killpg(pgid, sig):
        killed_groups.append((pgid, sig))
        return real_killpg(pgid, sig)

    monkeypatch.setattr(model_gateway.os, "killpg", checked_killpg)
    try:
        with pytest.raises(ModelGatewayHTTPError, match="TimeoutError"):
            await ModelGateway(runtime, cli_timeout=1.0).generate_json("extract", "system", {})
        pid = int(pid_file.read_text(encoding="utf-8"))
        assert killed_groups == [(pid, signal.SIGKILL)]
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        runtime.close()


def test_memory_ids_reach_the_model_but_agent_tokens_do_not():
    from memhub.cognitive import memory_id_for
    from memhub.runtime import RuntimeStore
    memory_id = memory_id_for("user/shared", "用户对青霉素过敏")
    assert redact_text(memory_id) == memory_id  # the model has to name it as a target_id
    assert redact_data({"KNOWN_MEMORIES": [{"id": memory_id}]}) == {"KNOWN_MEMORIES": [{"id": memory_id}]}


def test_issued_agent_tokens_are_redacted(tmp_path):
    from memhub.runtime import RuntimeStore
    token = RuntimeStore(tmp_path / "runtime.db").issue_agent_token("claude-code@mac")
    assert redact_text(f"token is {token}") == f"token is {REDACTED}"

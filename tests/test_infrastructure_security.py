from __future__ import annotations

import json
import multiprocessing
import os
import plistlib
import shlex
import shutil
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from memhub import service
from memhub.lifecycle import create_backup, restore_backup
from memhub.models import Memory, SourceEvent, utcnow
from memhub.repository import PRIVATE_DIRS, GitMemoryRepository
from memhub.runtime import RuntimeStore


def _take_in_process(path: str, barrier, output) -> None:
    runtime = RuntimeStore(path)
    try:
        barrier.wait()
        output.put(runtime.take_pending_context("shared"))
    finally:
        runtime.close()


def test_initialize_repairs_private_gitignore_rules_without_replacing_user_rules(tmp_path):
    repository = GitMemoryRepository(tmp_path / "repository")
    repository.initialize()
    gitignore = repository.root / ".gitignore"
    gitignore.write_text("# keep this user rule\n*.secret", encoding="utf-8")

    repository.initialize()
    repository.initialize()

    text = gitignore.read_text(encoding="utf-8")
    assert text.startswith("# keep this user rule\n*.secret\n")
    for directory in PRIVATE_DIRS:
        assert text.count(f"{directory}/") == 1


def test_put_memory_removes_stale_opposite_privacy_path(tmp_path):
    repository = GitMemoryRepository(tmp_path / "repository")
    repository.initialize()
    memory = Memory(id="mem-switch", content="switch privacy", source_agent="agent")

    repository.put_memory(memory)
    assert (repository.root / "memories/mem-switch.json").is_file()
    repository.put_memory(memory.model_copy(update={"sync_remote": False}))
    assert not (repository.root / "memories/mem-switch.json").exists()
    assert (repository.root / "private_memories/mem-switch.json").is_file()
    repository.put_memory(memory.model_copy(update={"sync_remote": True, "content": "public again"}))
    assert not (repository.root / "private_memories/mem-switch.json").exists()
    assert repository.get_memory(memory.id).content == "public again"
    assert len(repository.list_memories()) == 1


def test_local_event_deprecation_is_private_and_legacy_records_are_migrated(tmp_path):
    repository = GitMemoryRepository(tmp_path / "repository")
    repository.initialize()
    event = SourceEvent(
        event_id="evt-local",
        agent_id="agent",
        session_id="session",
        occurred_at=utcnow(),
        privacy_mode="local_only",
        user_text="private",
    )
    repository.put_event(event)
    repository.put_event_deprecation(event.event_id, "private reason", "agent")

    public = repository.root / "deprecations/events/evt-local.json"
    private = repository.root / "private_deprecations/events/evt-local.json"
    assert not public.exists()
    assert private.is_file()
    assert repository.deprecated_events() == {event.event_id}

    private.parent.mkdir(parents=True, exist_ok=True)
    os.replace(private, public)
    repository.initialize()
    assert not public.exists()
    assert private.is_file()
    tracked = subprocess.run(
        ["git", "ls-files", "private_deprecations"],
        cwd=repository.root,
        text=True,
        capture_output=True,
        check=True,
    ).stdout
    assert tracked == ""


def test_stale_job_with_live_owner_is_not_recovered_but_dead_owner_is(tmp_path):
    runtime = RuntimeStore(tmp_path / "runtime.db")
    try:
        job_id = runtime.enqueue("extract", {"event_id": "evt"})
        claimed = runtime.claim()
        assert claimed["id"] == job_id
        assert claimed["owner_pid"] == os.getpid()
        stale = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
        runtime.db.execute("UPDATE jobs SET updated_at=? WHERE id=?", (stale, job_id))
        runtime.db.commit()

        assert runtime.recover_stale_jobs(max_age_seconds=60) == 0
        assert runtime.db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()["status"] == "running"

        process = subprocess.Popen([sys.executable, "-c", "pass"])
        process.wait(timeout=10)
        runtime.db.execute("UPDATE jobs SET owner_pid=? WHERE id=?", (process.pid, job_id))
        runtime.db.commit()
        assert runtime.recover_stale_jobs(max_age_seconds=60) == 1
        recovered = runtime.db.execute("SELECT status,owner_pid FROM jobs WHERE id=?", (job_id,)).fetchone()
        assert recovered["status"] == "pending"
        assert recovered["owner_pid"] is None
    finally:
        runtime.close()


def test_runtime_adds_owner_pid_to_legacy_jobs_table(tmp_path):
    path = tmp_path / "runtime.db"
    RuntimeStore(path).close()
    with sqlite3.connect(path) as database:
        database.execute("ALTER TABLE jobs DROP COLUMN owner_pid")

    runtime = RuntimeStore(path)
    try:
        columns = {row[1] for row in runtime.db.execute("PRAGMA table_info(jobs)")}
        assert "owner_pid" in columns
        job_id = runtime.enqueue("legacy", {})
        runtime.claim()
        stale = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
        runtime.db.execute("UPDATE jobs SET updated_at=?,owner_pid=NULL WHERE id=?", (stale, job_id))
        runtime.db.commit()
        assert runtime.recover_stale_jobs(max_age_seconds=60) == 1
    finally:
        runtime.close()


def test_pending_context_is_taken_exactly_once_across_processes(tmp_path):
    path = tmp_path / "runtime.db"
    runtime = RuntimeStore(path)
    try:
        for index in range(20):
            runtime.put_pending_context("shared", f"context-{index}")
    finally:
        runtime.close()

    methods = multiprocessing.get_all_start_methods()
    context = multiprocessing.get_context("fork" if "fork" in methods else "spawn")
    barrier = context.Barrier(4)
    output = context.Queue()
    processes = [context.Process(target=_take_in_process, args=(str(path), barrier, output)) for _ in range(4)]
    for process in processes:
        process.start()
    batches = [output.get(timeout=20) for _ in processes]
    for process in processes:
        process.join(timeout=20)
        assert process.exitcode == 0
    output.close()

    taken = [text for batch in batches for text in batch]
    assert sorted(taken) == sorted(f"context-{index}" for index in range(20))
    assert len(taken) == len(set(taken))
    runtime = RuntimeStore(path)
    try:
        assert runtime.take_pending_context("shared") == []
    finally:
        runtime.close()


def test_backup_redacts_pem_camel_case_credentials_and_git_helpers(tmp_path):
    repository = GitMemoryRepository(tmp_path / "repository")
    repository.initialize()
    pem = "-----BEGIN RSA PRIVATE KEY-----\nTOP-SECRET-PEM-BODY\n-----END RSA PRIVATE KEY-----"
    subprocess.run(
        ["git", "config", "http.extraheader", "Authorization: Basic SUPER-SECRET-HEADER"],
        cwd=repository.root,
        check=True,
    )
    subprocess.run(
        ["git", "config", "credential.helper", "store --file=/tmp/DO-NOT-COPY"],
        cwd=repository.root,
        check=True,
    )
    subprocess.run(
        ["git", "config", "core.hooksPath", "/tmp/DO-NOT-LOAD-HOOKS"],
        cwd=repository.root,
        check=True,
    )

    runtime = RuntimeStore(tmp_path / "runtime.db")
    try:
        runtime.set_config("clientSecret", "camel-case-secret")
        runtime.set_config("settings", {"region": "local", "nested": {"refreshToken": "refresh-secret"}})
        job_id = runtime.enqueue("extract", {"note": pem, "clientSecret": "payload-secret"})
        runtime.db.execute("UPDATE jobs SET last_error=? WHERE id=?", (pem, job_id))
        runtime.db.commit()
        backup = tmp_path / "backup"
        create_backup(repository, backup, runtime)
    finally:
        runtime.close()

    jobs = json.loads((backup / "runtime/jobs.json").read_text(encoding="utf-8"))
    assert jobs[0]["payload"] == {"note": "[redacted]"}
    assert jobs[0]["last_error"] == "[redacted]"
    config = json.loads((backup / "runtime/config.json").read_text(encoding="utf-8"))
    assert "clientSecret" not in config
    assert config["settings"] == {"region": "local", "nested": {}}
    copied_git_config = (backup / "repository/.git/config").read_text(encoding="utf-8").lower()
    assert "extraheader" not in copied_git_config
    assert "helper" not in copied_git_config
    assert "hookspath" not in copied_git_config
    for path in backup.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            assert b"TOP-SECRET-PEM-BODY" not in content
            assert b"SUPER-SECRET-HEADER" not in content
            assert b"DO-NOT-COPY" not in content
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["git_hooks_included"] is False


def test_restore_forces_a_commit_without_executing_malicious_pre_commit_hook(tmp_path):
    repository = GitMemoryRepository(tmp_path / "repository")
    repository.initialize()
    marker = tmp_path / "hook-executed"
    hook = "#!/bin/sh\nprintf executed > " + shlex.quote(str(marker)) + "\n"
    source_hook = repository.root / ".git/hooks/pre-commit"
    source_hook.write_text(hook, encoding="utf-8")
    source_hook.chmod(0o755)

    backup = tmp_path / "backup"
    create_backup(repository, backup)
    assert not (backup / "repository/.git/hooks/pre-commit").exists()

    # Simulate an untrusted backup as well as an untrusted source repository.
    # The untracked file guarantees initialize() has a commit to make.
    backup_hook = backup / "repository/.git/hooks/pre-commit"
    backup_hook.write_text(hook, encoding="utf-8")
    backup_hook.chmod(0o755)
    (backup / "repository/restore-trigger.txt").write_text("commit required\n", encoding="utf-8")
    result = restore_backup(backup, tmp_path / "restored")

    assert result["head"] != result["backed_up_head"]
    assert not marker.exists()
    assert not (tmp_path / "restored/repository/.git/hooks/pre-commit").exists()


def test_live_backup_holds_repository_transaction_against_writers(tmp_path, monkeypatch):
    repository = GitMemoryRepository(tmp_path / "repository")
    repository.initialize()
    entered_copy = threading.Event()
    finish_copy = threading.Event()
    writer_finished = threading.Event()
    original_copytree = shutil.copytree

    def paused_copytree(source, destination, *args, **kwargs):
        entered_copy.set()
        assert finish_copy.wait(timeout=10)
        return original_copytree(source, destination, *args, **kwargs)

    monkeypatch.setattr("memhub.lifecycle.shutil.copytree", paused_copytree)
    errors = []

    def backup():
        try:
            create_backup(repository, tmp_path / "backup")
        except Exception as exc:  # pragma: no cover - surfaced by the join assertions
            errors.append(exc)

    def writer():
        repository.put_memory(Memory(id="mem-late", content="late", source_agent="agent"))
        writer_finished.set()

    backup_thread = threading.Thread(target=backup)
    backup_thread.start()
    assert entered_copy.wait(timeout=10)
    writer_thread = threading.Thread(target=writer)
    writer_thread.start()
    assert not writer_finished.wait(timeout=0.2)
    finish_copy.set()
    backup_thread.join(timeout=20)
    writer_thread.join(timeout=20)
    assert not backup_thread.is_alive()
    assert not writer_thread.is_alive()
    assert errors == []
    assert writer_finished.is_set()
    assert not (tmp_path / "backup/repository/memories/mem-late.json").exists()
    assert (repository.root / "memories/mem-late.json").is_file()


def test_launchd_plist_escapes_command_paths_and_environment(tmp_path, monkeypatch):
    home = tmp_path / "home & <memory>"
    plist = tmp_path / "agent & <memory>.plist"
    command = ["/opt/python & <special>", 'arg"><bad>']
    monkeypatch.setattr(service, "platform", lambda: "launchd")
    monkeypatch.setattr(service, "_plist_path", lambda: plist)
    monkeypatch.setattr(service, "_command", lambda port: command)
    monkeypatch.setattr(service, "start", lambda: {"status": "running"})
    monkeypatch.setenv("PATH", "/bin:&<bad>")

    assert service.install(home, 8787)["status"] == "running"
    parsed = plistlib.loads(plist.read_bytes())
    assert parsed["ProgramArguments"] == command
    assert parsed["EnvironmentVariables"] == {"MEMHUB_HOME": str(home), "PATH": "/bin:&<bad>"}
    assert parsed["StandardOutPath"] == str(home / "logs/hub.log")


def test_systemd_quotes_command_and_environment_without_shell_expansion(tmp_path, monkeypatch):
    home = tmp_path / "home with spaces%$"
    unit = tmp_path / "agent-memory.service"
    command = ["/opt/a b/python", "-m", "uvicorn", 'value"%\\path']
    monkeypatch.setattr(service, "platform", lambda: "systemd")
    monkeypatch.setattr(service, "_unit_path", lambda: unit)
    monkeypatch.setattr(service, "_command", lambda port: command)
    monkeypatch.setattr(service, "_run", lambda *args: SimpleNamespace(returncode=0, stderr=""))

    assert service.install(home, 8787)["status"] == "installed"
    text = unit.read_text(encoding="utf-8")
    environment = next(line for line in text.splitlines() if line.startswith("Environment="))
    assert environment == f'Environment=MEMHUB_HOME="{str(home).replace("%", "%%")}"'
    exec_start = next(line for line in text.splitlines() if line.startswith("ExecStart="))
    assert shlex.split(exec_start.removeprefix("ExecStart=").replace("%%", "%")) == command

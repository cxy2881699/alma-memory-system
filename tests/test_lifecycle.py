from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from install import bootstrap as bootstrap_module
from memhub.lifecycle import LifecycleError, create_backup, diagnose, restore_backup
from memhub.models import iso_now, stable_id
from memhub.repository import GitMemoryRepository
from memhub.runtime import RuntimeStore


def git(path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=path,
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.strip()


def enqueue(runtime: RuntimeStore, kind: str, payload: dict) -> str:
    """Seed a job without relying on the unrelated, currently broken enqueue helper."""
    job_id = stable_id("job", kind, json.dumps(payload, sort_keys=True, ensure_ascii=False))
    now = iso_now()
    with runtime._lock:
        runtime.db.execute(
            "INSERT OR IGNORE INTO jobs(id,kind,payload,status,available_at,created_at,updated_at) "
            "VALUES(?,?,?,'pending',?,?,?)",
            (job_id, kind, json.dumps(payload, ensure_ascii=False, sort_keys=True), time.time(), now, now),
        )
        runtime.db.commit()
    return job_id


def make_unpushed_repository(tmp_path: Path) -> tuple[GitMemoryRepository, str, str]:
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git(remote, "init", "--bare")

    repository = GitMemoryRepository(tmp_path / "source")
    repository.initialize(remote=str(remote))
    repository.commit("Initialize memory repository")
    git(repository.root, "push", "-u", "origin", "main")

    unpublished = repository.root / "notes" / "unpublished.txt"
    unpublished.parent.mkdir()
    unpublished.write_text("recovered only if Git history is backed up\n", encoding="utf-8")
    unpublished_head = repository.commit("Unpushed memory commit")
    pushed_head = git(repository.root, "rev-parse", "origin/main")
    assert unpublished_head != pushed_head
    return repository, unpublished_head, pushed_head


def assert_excluded_values_are_absent(backup: Path, values: list[str]) -> None:
    for path in backup.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            for value in values:
                assert value.encode() not in content, f"{value!r} leaked into {path}"


def test_backup_includes_unpushed_commits_but_never_runtime_secrets(tmp_path):
    repository, unpublished_head, pushed_head = make_unpushed_repository(tmp_path)
    remote_token = "ghp_1234567890abcdef"
    repository.set_remote(f"https://{remote_token}@example.com/memory.git?access_token={remote_token}")

    runtime = RuntimeStore(tmp_path / "source-runtime.db")
    try:
        api_key = "sk-test-super-secret-api-key-123456789"
        agent_token = runtime.issue_agent_token("agent-a")
        nested_token = "mem_1234567890abcdefghijk"
        runtime.set_secret("openai_key", api_key)
        runtime.set_config("api_key", api_key)
        runtime.set_config("region", "local")
        runtime.set_config(
            "model_providers",
            [{"base_url": "https://models.example/v1", "api_key": api_key}],
        )
        pending_id = enqueue(
            runtime,
            "extract",
            {"event_id": "evt-local", "authorization": nested_token},
        )
        enqueue(runtime, "running-job", {"event_id": "not-exported"})
        claimed = runtime.claim("running-job")
        assert claimed["kind"] == "running-job"
        assert runtime.db.execute(
            "SELECT status FROM jobs WHERE id=?", (claimed["id"],)
        ).fetchone()["status"] == "running"

        backup = tmp_path / "backup"
        result = create_backup(repository, backup, runtime)

        assert result["status"] == "ok"
        assert (backup / "repository" / ".git").is_dir()
        assert git(backup / "repository", "rev-parse", "HEAD") == unpublished_head
        assert git(backup / "repository", "rev-parse", "origin/main") == pushed_head
        assert "Unpushed memory commit" in git(backup / "repository", "log", "-1", "--format=%s")
        assert result["pending_jobs"] == 1

        jobs = json.loads((backup / "runtime" / "jobs.json").read_text(encoding="utf-8"))
        assert [job["id"] for job in jobs] == [pending_id]
        assert jobs[0]["payload"] == {"event_id": "evt-local"}
        config = json.loads((backup / "runtime" / "config.json").read_text(encoding="utf-8"))
        assert config["region"] == "local"
        assert config["model_providers"] == [{"base_url": "https://models.example/v1"}]
        assert "api_key" not in config
        assert_excluded_values_are_absent(backup, [api_key, agent_token, nested_token, remote_token])
    finally:
        runtime.close()


def test_restore_recreates_history_and_pending_state_without_secrets(tmp_path):
    repository, unpublished_head, _ = make_unpushed_repository(tmp_path)
    runtime = RuntimeStore(tmp_path / "source-runtime.db")
    try:
        secret = "sk-restore-must-not-copy-this-key-123456"
        runtime.set_secret("openai_key", secret)
        token = runtime.issue_agent_token("agent-a")
        runtime.set_config("region", "local")
        pending_id = enqueue(runtime, "extract", {"event_id": "evt-local"})
        backup = tmp_path / "backup"
        create_backup(repository, backup, runtime)
    finally:
        runtime.close()

    destination = tmp_path / "restored"
    result = restore_backup(backup, destination)
    restored_repository = GitMemoryRepository(destination / "repository")
    assert result["status"] == "ok"
    assert result["head"] == unpublished_head
    assert restored_repository.head() == unpublished_head
    assert (destination / "repository" / "notes" / "unpublished.txt").is_file()

    restored_runtime = RuntimeStore(destination / "runtime.db")
    try:
        assert restored_runtime.get_config("region") == "local"
        assert restored_runtime.get_secret("openai_key") == ""
        assert not restored_runtime.verify_agent("agent-a", token)
        jobs = restored_runtime.list_jobs()
        assert [(job["id"], job["status"]) for job in jobs] == [(pending_id, "pending")]
        assert jobs[0]["payload"] == json.dumps({"event_id": "evt-local"}, ensure_ascii=False, sort_keys=True)
        assert_excluded_values_are_absent(destination, [secret, token])
    finally:
        restored_runtime.close()

    with pytest.raises(LifecycleError, match="new or empty"):
        restore_backup(backup, destination)


def test_diagnostics_report_unpushed_commits_with_an_action(tmp_path):
    repository, _, _ = make_unpushed_repository(tmp_path)
    result = diagnose(repository)

    assert result["status"] == "warning"
    unpushed = next(check for check in result["checks"] if check["name"] == "unpushed_commits")
    assert unpushed["status"] == "warning"
    assert unpushed["details"]["ahead"] == 1
    assert "Back up now" in unpushed["action"]
    json.dumps(result)


def test_diagnostics_report_missing_repository_as_actionable_error(tmp_path):
    result = diagnose(tmp_path / "missing")
    assert result["status"] == "error"
    assert result["checks"][0]["status"] == "error"
    assert "Restore" in result["checks"][0]["action"]


def test_bootstrap_preflight_and_install_state_are_idempotent(tmp_path):
    readiness = bootstrap_module.preflight()
    assert readiness["status"] == "ok", readiness
    destination = tmp_path / "install"

    first = bootstrap_module.bootstrap_install(destination)
    assert first["status"] == "ok", first
    assert first["created"] is True
    assert first["remote_changes"] is False
    state_path = destination / "install-state.json"
    original_state = state_path.read_bytes()
    original = json.loads(original_state)

    second = bootstrap_module.bootstrap_install(destination)
    assert second["status"] == "ok"
    assert second["created"] is False
    assert second["install_id"] == first["install_id"]
    assert state_path.read_bytes() == original_state
    assert json.loads(state_path.read_text(encoding="utf-8"))["created_at"] == original["created_at"]
    assert GitMemoryRepository(destination / "repository").head()
    assert json.loads(bootstrap_module.json_output(second))["status"] == "ok"


def test_bootstrap_failed_preflight_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap_module.sys, "version_info", SimpleNamespace(major=3, minor=11, micro=9))
    monkeypatch.setattr(bootstrap_module.shutil, "which", lambda name: None)
    destination = tmp_path / "not-installed"

    result = bootstrap_module.bootstrap_install(destination)
    assert result["status"] == "error"
    assert result["stage"] == "preflight"
    assert {check["status"] for check in result["checks"]} == {"error"}
    assert not destination.exists()


def test_manifest_describes_commands_health_and_config_contract():
    manifest_path = Path(__file__).parents[1] / "install" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert set(manifest["commands"]) == {"backup", "restore", "diagnose", "bootstrap"}
    assert manifest["health"]["overall_statuses"] == ["ok", "warning", "error"]
    assert "secrets table" in manifest["config"]["runtime_contract"]["excluded"]
    assert manifest["safety"]["automatic_remote_changes"] is False
    assert manifest["safety"]["shell_download_execution"] is False

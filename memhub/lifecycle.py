from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .repository import GitMemoryRepository, RepositoryError
from .runtime import RuntimeStore


BACKUP_FORMAT = "agent-memory-backup"
BACKUP_VERSION = 1
_REDACTED = "[redacted]"
_SENSITIVE_NAME = re.compile(
    r"(?:^|_)(?:api_?key|key|token|secret|password|passwd|"
    r"credentials?|authorization|auth|cookie|private_?key|"
    r"access_?key)(?:$|_)",
    re.IGNORECASE,
)
_SECRET_VALUE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{8,}|mem_[A-Za-z0-9_-]{12,}|"
    r"gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,}|"
    r"xox[baprs]-[A-Za-z0-9-]{8,}|AKIA[A-Z0-9]{12,}|"
    r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"
)
_PEM_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
    re.DOTALL,
)


class LifecycleError(RuntimeError):
    """A backup, restore, or diagnostic operation could not be completed."""


def _path(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def _repository_path(repository: str | Path | GitMemoryRepository) -> Path:
    return repository.root if isinstance(repository, GitMemoryRepository) else _path(repository)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _empty_destination(path: Path) -> None:
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise LifecycleError(f"Destination must be a new or empty directory: {path}")


def _sensitive_name(value: str) -> bool:
    camel_separated = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)
    normalized = re.sub(r"[^a-z0-9]+", "_", camel_separated.lower()).strip("_")
    return bool(_SENSITIVE_NAME.search(normalized))


def _redact_text(value: str) -> str:
    value = _PEM_PRIVATE_KEY.sub(_REDACTED, value)
    return _SECRET_VALUE.sub(_REDACTED, value)


def _clean(value: Any) -> Any:
    """Remove secret-bearing fields and redact common credential value formats."""
    if isinstance(value, dict):
        return {
            str(key): _clean(item)
            for key, item in value.items()
            if not _sensitive_name(str(key))
        }
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, tuple):
        return [_clean(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value


def _read_runtime(runtime: str | Path | RuntimeStore | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if runtime is None:
        return [], {}

    owns_connection = not isinstance(runtime, RuntimeStore)
    if owns_connection:
        database_path = _path(runtime)
        if not database_path.is_file():
            raise LifecycleError(f"Runtime database does not exist: {database_path}")
        try:
            connection = sqlite3.connect(database_path.as_uri() + "?mode=ro", uri=True)
        except sqlite3.Error as exc:
            raise LifecycleError(f"Cannot open runtime database: {exc}") from exc
    else:
        connection = runtime.db
        runtime._lock.acquire()

    connection.row_factory = sqlite3.Row
    try:
        # Keep config and jobs on one SQLite snapshot even when another process
        # writes between the two reads. The store lock protects shared threads.
        connection.execute("BEGIN")
        config: dict[str, Any] = {}
        for row in connection.execute("SELECT key, value FROM config ORDER BY key"):
            key = str(row["key"])
            if _sensitive_name(key):
                continue
            try:
                value = json.loads(row["value"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise LifecycleError(f"Runtime config {key!r} is not valid JSON") from exc
            config[key] = _clean(value)

        jobs: list[dict[str, Any]] = []
        for row in connection.execute(
            "SELECT * FROM jobs WHERE status='pending' ORDER BY created_at, id"
        ):
            job = dict(row)
            try:
                job["payload"] = json.loads(job["payload"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise LifecycleError(f"Pending job {job.get('id')!r} has invalid JSON") from exc
            jobs.append(_clean(job))
        connection.commit()
        return jobs, config
    except sqlite3.Error as exc:
        connection.rollback()
        raise LifecycleError(f"Cannot read runtime state: {exc}") from exc
    except Exception:
        connection.rollback()
        raise
    finally:
        if owns_connection:
            connection.close()
        else:
            runtime._lock.release()


def _without_url_credentials(value: str) -> str:
    """Remove credentials and query strings from a copied Git remote URL."""
    value = _redact_text(value.strip())
    try:
        parsed = urlsplit(value)
        if not parsed.scheme or not parsed.hostname:
            return value
        host = parsed.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        try:
            port = f":{parsed.port}" if parsed.port is not None else ""
        except ValueError:
            port = ""
        return urlunsplit((parsed.scheme, host + port, parsed.path, "", ""))
    except ValueError:
        return re.sub(r"(https?://)[^/@\s]+@", r"\1", value)


def _scrub_copied_git_config(repository: Path) -> None:
    """Remove credentials and settings that could load or execute external config."""
    config = repository / ".git" / "config"
    if not config.is_file():
        return
    lines = []
    section = ""
    omit_section = False
    for line in config.read_text(encoding="utf-8").splitlines(keepends=True):
        ending = "\n" if line.endswith("\n") else ""
        body = line[:-1] if ending else line
        header = re.match(r"^\s*\[([^\]\"]+)(?:\s+\"(.*)\")?\]\s*$", body)
        if header:
            section = header.group(1).strip().lower()
            omit_section = section in {"include", "includeif"}
            if omit_section:
                continue
            if header.group(2):
                cleaned = _without_url_credentials(header.group(2))
                body = f'[{header.group(1)} "{cleaned}"]'
            lines.append(body + ending)
            continue
        if omit_section:
            continue
        key_match = re.match(r"^(\s*)([A-Za-z][A-Za-z0-9.-]*)\s*=", body)
        key = key_match.group(2).lower() if key_match else ""
        if ((section == "http" and key == "extraheader")
                or (section == "credential" and key in {"helper", "credentialhelper"})
                or (section == "core" and key == "hookspath")):
            continue
        if re.match(r"^\s*(?:url|pushurl)\s*=", body):
            config_key, _, value = body.partition("=")
            body = f"{config_key}= {_without_url_credentials(value)}"
        else:
            body = _redact_text(body)
        lines.append(body + ending)
    config.write_text("".join(lines), encoding="utf-8")


def _neutralize_git_hooks(repository: Path) -> None:
    """Use an empty hooks directory; copied or configured hooks must never run."""
    hooks = repository / ".git" / "hooks"
    if hooks.is_symlink() or (hooks.exists() and not hooks.is_dir()):
        hooks.unlink()
    elif hooks.is_dir():
        shutil.rmtree(hooks)
    hooks.mkdir(parents=True, exist_ok=True)


def create_backup(
    repository: str | Path | GitMemoryRepository,
    destination: str | Path,
    runtime: str | Path | RuntimeStore | None = None,
) -> dict[str, Any]:
    """Back up a complete Git worktree and non-secret pending runtime state.

    The destination must be absent or empty. Runtime secrets, agent tokens,
    completed/failed/running jobs, model logs, and delivery history are not exported.
    """
    source = _repository_path(repository)
    target = _path(destination)
    if not source.is_dir():
        raise LifecycleError(f"Memory repository does not exist: {source}")
    if not (source / ".git").is_dir():
        raise LifecycleError(f"Memory repository is not a Git worktree: {source}")
    if target == source or source in target.parents:
        raise LifecycleError("Backup destination cannot be inside the memory repository")
    _empty_destination(target)

    source_repository = repository if isinstance(repository, GitMemoryRepository) else GitMemoryRepository(source)
    try:
        # Repository writers use this same re-entrant cross-process lock. Runtime
        # tables are exported from one SQLite snapshot while the copy is made.
        with source_repository.transaction():
            jobs, config = _read_runtime(runtime)
            target.mkdir(parents=True, exist_ok=True)
            copied_repository = target / "repository"
            shutil.copytree(source, copied_repository)
            _scrub_copied_git_config(copied_repository)
            _neutralize_git_hooks(copied_repository)
            runtime_directory = target / "runtime"
            runtime_directory.mkdir()
            (runtime_directory / "jobs.json").write_text(
                json.dumps(jobs, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            (runtime_directory / "config.json").write_text(
                json.dumps(config, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            head = source_repository.head()
            manifest = {
                "format": BACKUP_FORMAT,
                "version": BACKUP_VERSION,
                "created_at": _now(),
                "repository": "repository",
                "head": head,
                "pending_jobs": len(jobs),
                "config_entries": len(config),
                "secrets_included": False,
                "git_hooks_included": False,
            }
            (target / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            return {
                "status": "ok",
                "backup": str(target),
                "repository": str(copied_repository),
                "head": head,
                "pending_jobs": len(jobs),
                "config_entries": len(config),
            }
    except (OSError, shutil.Error, RepositoryError) as exc:
        raise LifecycleError(f"Backup failed: {exc}") from exc


def _load_backup(backup: Path) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    try:
        manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
        jobs = json.loads((backup / "runtime" / "jobs.json").read_text(encoding="utf-8"))
        config = json.loads((backup / "runtime" / "config.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LifecycleError(f"Invalid or incomplete backup: {exc}") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("format") != BACKUP_FORMAT
        or manifest.get("version") != BACKUP_VERSION
        or manifest.get("repository") != "repository"
        or not (backup / "repository" / ".git").is_dir()
        or not isinstance(jobs, list)
        or not isinstance(config, dict)
    ):
        raise LifecycleError("Unsupported or invalid memory backup")
    return manifest, jobs, config


def _restore_runtime(
    database_path: Path,
    jobs: list[dict[str, Any]],
    config: dict[str, Any],
) -> tuple[int, int]:
    store = RuntimeStore(database_path)
    try:
        restored_config = 0
        for key, value in config.items():
            if not _sensitive_name(str(key)):
                store.set_config(str(key), _clean(value))
                restored_config += 1

        restored_jobs = 0
        for exported in jobs:
            if not isinstance(exported, dict) or exported.get("status") != "pending":
                continue
            try:
                payload = _clean(exported["payload"])
                job_id = str(exported["id"])
                kind = str(exported["kind"])
                attempts = max(0, int(exported.get("attempts", 0)))
                available_at = float(exported["available_at"])
            except (KeyError, TypeError, ValueError) as exc:
                raise LifecycleError("Backup contains an invalid pending job") from exc
            now = _now()
            with store._lock:
                cursor = store.db.execute(
                    "INSERT OR IGNORE INTO jobs"
                    "(id,kind,payload,status,attempts,available_at,last_error,created_at,updated_at) "
                    "VALUES(?,?,?,'pending',?,?,?,?,?)",
                    (
                        job_id,
                        kind,
                        json.dumps(payload, ensure_ascii=False, sort_keys=True),
                        attempts,
                        available_at,
                        str(exported.get("last_error", ""))[:4000],
                        str(exported.get("created_at", now)),
                        str(exported.get("updated_at", now)),
                    ),
                )
                store.db.commit()
            restored_jobs += cursor.rowcount
        return restored_jobs, restored_config
    finally:
        store.close()


def restore_backup(backup: str | Path, destination: str | Path) -> dict[str, Any]:
    """Restore into a new/empty install directory and rebuild the Git repository.

    The restored layout is ``destination/repository`` and ``destination/runtime.db``.
    No remote is contacted and no credentials are recreated.
    """
    source = _path(backup)
    target = _path(destination)
    _empty_destination(target)
    manifest, jobs, config = _load_backup(source)

    try:
        target.mkdir(parents=True, exist_ok=True)
        restored_repository = target / "repository"
        shutil.copytree(source / "repository", restored_repository)
        _scrub_copied_git_config(restored_repository)
        _neutralize_git_hooks(restored_repository)
        # initialize() recreates missing standard directories/files without replacing
        # restored content and leaves all recovered Git history intact.
        repository = GitMemoryRepository(restored_repository)
        repository.initialize()
        restored_jobs, restored_config = _restore_runtime(target / "runtime.db", jobs, config)
        return {
            "status": "ok",
            "repository": str(restored_repository),
            "runtime": str(target / "runtime.db"),
            "head": repository.head(),
            "pending_jobs": restored_jobs,
            "config_entries": restored_config,
            "backed_up_head": manifest.get("head", ""),
        }
    except (OSError, shutil.Error, RepositoryError, sqlite3.Error) as exc:
        raise LifecycleError(f"Restore failed: {exc}") from exc


def _git(repository: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=repository,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LifecycleError(f"Cannot run local Git diagnostic: {exc}") from exc


def _check(name: str, status: str, message: str, action: str, **details: Any) -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "message": message,
        "action": action,
        "details": details,
    }


def _repository_diagnostics(repository: Path) -> list[dict[str, Any]]:
    if not repository.is_dir():
        return [
            _check(
                "repository",
                "error",
                "Memory repository is missing.",
                "Restore a backup or initialize a new memory repository.",
                path=str(repository),
            )
        ]
    if not (repository / ".git").is_dir():
        return [
            _check(
                "repository",
                "error",
                "The memory directory is not a Git worktree.",
                "Restore a complete backup; do not discard recoverable memory files.",
                path=str(repository),
            )
        ]

    checks = [
        _check(
            "repository",
            "ok",
            "Memory repository and Git metadata are present.",
            "No action required.",
            path=str(repository),
        )
    ]
    repo = GitMemoryRepository(repository)
    head = repo.head()
    if not head:
        checks.append(
            _check(
                "git_head",
                "warning",
                "The repository has no commits.",
                "Commit the initial memory state so it can be recovered.",
            )
        )
        return checks

    dirty = bool(_git(repository, "status", "--porcelain").stdout.strip())
    checks.append(
        _check(
            "working_tree",
            "warning" if dirty else "ok",
            "Uncommitted memory changes exist." if dirty else "The working tree is clean.",
            "Review and commit memory changes." if dirty else "No action required.",
        )
    )

    upstream = _git(repository, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    if upstream.returncode == 0:
        name = upstream.stdout.strip()
        ahead_result = _git(repository, "rev-list", "--count", f"{name}..HEAD")
        ahead = int(ahead_result.stdout.strip()) if ahead_result.returncode == 0 else 0
        checks.append(
            _check(
                "unpushed_commits",
                "warning" if ahead else "ok",
                f"{ahead} local commit(s) have not been pushed." if ahead else "No commits are ahead of the local upstream ref.",
                "Back up now, then push after reviewing the remote." if ahead else "No action required.",
                ahead=ahead,
            )
        )
    elif repo.remote_url():
        checks.append(
            _check(
                "unpushed_commits",
                "warning",
                "No upstream ref is configured; unpushed commits cannot be counted locally.",
                "Create a backup, then configure or review the upstream before pushing.",
                ahead=None,
            )
        )
    else:
        checks.append(
            _check(
                "unpushed_commits",
                "ok",
                "This is a local-only repository.",
                "Use local backups; configure a remote only if desired.",
                ahead=None,
            )
        )
    return checks


def _runtime_diagnostics(runtime: str | Path | RuntimeStore) -> list[dict[str, Any]]:
    try:
        jobs, config = _read_runtime(runtime)
    except LifecycleError as exc:
        return [
            _check(
                "runtime",
                "error",
                str(exc),
                "Repair the runtime database or restore pending jobs from a backup.",
            )
        ]
    failed = running = 0
    owns_connection = not isinstance(runtime, RuntimeStore)
    connection = None
    try:
        if owns_connection:
            connection = sqlite3.connect(_path(runtime).as_uri() + "?mode=ro", uri=True)
        else:
            connection = runtime.db
        failed = connection.execute("SELECT COUNT(*) FROM jobs WHERE status='failed'").fetchone()[0]
        running = connection.execute("SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone()[0]
    except sqlite3.Error as exc:
        return [
            _check(
                "runtime",
                "error",
                f"Cannot inspect job statuses: {exc}",
                "Repair the runtime database or restore pending jobs from a backup.",
            )
        ]
    finally:
        if owns_connection and connection is not None:
            connection.close()

    status = "warning" if failed or running else "ok"
    problems = []
    if failed:
        problems.append(f"{failed} failed job(s)")
    if running:
        problems.append(f"{running} running job(s) may be interrupted")
    message = "; ".join(problems) if problems else "Runtime state is readable."
    action = "Review failed/interrupted jobs and retry them after fixing the cause." if problems else "No action required."
    return [
        _check(
            "runtime",
            status,
            message,
            action,
            pending_jobs=len(jobs),
            running_jobs=running,
            failed_jobs=failed,
            config_entries=len(config),
        )
    ]


def diagnose(
    repository: str | Path | GitMemoryRepository,
    runtime: str | Path | RuntimeStore | None = None,
) -> dict[str, Any]:
    """Run local-only diagnostics and return actionable, JSON-safe results."""
    checks = _repository_diagnostics(_repository_path(repository))
    if runtime is not None:
        checks.extend(_runtime_diagnostics(runtime))
    overall = "error" if any(item["status"] == "error" for item in checks) else (
        "warning" if any(item["status"] == "warning" for item in checks) else "ok"
    )
    return {"status": overall, "checks": checks}

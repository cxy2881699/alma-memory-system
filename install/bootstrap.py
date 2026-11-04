from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


INSTALL_FORMAT = "agent-memory-install"
INSTALL_VERSION = 1
MINIMUM_PYTHON = (3, 12)


def _check(name: str, status: str, message: str, action: str, **details: Any) -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "message": message,
        "action": action,
        "details": details,
    }


def preflight() -> dict[str, Any]:
    """Check local prerequisites without installing or contacting anything."""
    version = sys.version_info
    python_ok = (version.major, version.minor) >= MINIMUM_PYTHON
    python_check = _check(
        "python",
        "ok" if python_ok else "error",
        f"Detected Python {version.major}.{version.minor}.{version.micro}.",
        "No action required." if python_ok else "Run bootstrap with Python 3.12 or newer.",
        minimum="3.12",
    )

    executable = shutil.which("git")
    git_check: dict[str, Any]
    if not executable:
        git_check = _check(
            "git",
            "error",
            "Git is not available on PATH.",
            "Install Git and make it available on PATH, then rerun bootstrap.",
        )
    else:
        try:
            result = subprocess.run(
                [executable, "--version"],
                text=True,
                capture_output=True,
                timeout=15,
                check=False,
            )
            git_ok = result.returncode == 0
            git_check = _check(
                "git",
                "ok" if git_ok else "error",
                (result.stdout or result.stderr).strip() or "Git version check failed.",
                "No action required." if git_ok else "Repair the local Git installation, then rerun bootstrap.",
                executable=executable,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            git_check = _check(
                "git",
                "error",
                f"Git version check failed: {exc}",
                "Repair the local Git installation, then rerun bootstrap.",
                executable=executable,
            )

    checks = [python_check, git_check]
    return {
        "status": "error" if any(item["status"] == "error" for item in checks) else "ok",
        "checks": checks,
    }


def json_output(result: dict[str, Any]) -> str:
    """Serialize any bootstrap result for a JSON-emitting caller."""
    return json.dumps(result, ensure_ascii=False, sort_keys=True)


def _read_state(path: Path) -> dict[str, Any]:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read install state: {exc}") from exc
    if (
        not isinstance(state, dict)
        or state.get("format") != INSTALL_FORMAT
        or state.get("version") != INSTALL_VERSION
        or state.get("repository") != "repository"
        or state.get("runtime") != "runtime.db"
        or not isinstance(state.get("install_id"), str)
        or not isinstance(state.get("created_at"), str)
    ):
        raise ValueError("Install state has an unsupported or invalid format")
    return state


def _write_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=path.name + ".",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_name = temporary.name
            json.dump(state, temporary, ensure_ascii=False, indent=2, sort_keys=True)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_name, path)
        temporary_name = None
        try:
            path.chmod(0o600)
        except OSError:
            pass
    finally:
        if temporary_name is not None:
            try:
                os.unlink(temporary_name)
            except OSError:
                pass


def bootstrap_install(destination: str | Path) -> dict[str, Any]:
    from memhub.repository import GitMemoryRepository, RepositoryError
    from memhub.runtime import RuntimeStore

    """Create or resume a local install with idempotent JSON state.

    This function performs no downloads, secret prompts, external service setup,
    remote configuration, pushes, or other remote changes.
    """
    readiness = preflight()
    if readiness["status"] != "ok":
        return {
            "status": "error",
            "stage": "preflight",
            "checks": readiness["checks"],
            "action": "Fix the failed prerequisites and rerun bootstrap; no install state was written.",
        }

    root = Path(destination).expanduser().resolve()
    state_path = root / "install-state.json"
    try:
        if root.exists() and not root.is_dir():
            raise ValueError(f"Install destination is not a directory: {root}")
        root.mkdir(parents=True, exist_ok=True)
        state_exists = state_path.exists()
        if state_exists:
            state = _read_state(state_path)
        else:
            state = {
                "format": INSTALL_FORMAT,
                "version": INSTALL_VERSION,
                "install_id": uuid.uuid4().hex,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "repository": "repository",
                "runtime": "runtime.db",
                "secrets_stored": False,
            }

        repository = GitMemoryRepository(root / "repository")
        repository.initialize()
        runtime = RuntimeStore(root / "runtime.db")
        runtime.close()
        if not state_exists:
            _write_state(state_path, state)

        result = {
            "status": "ok",
            "install_id": state["install_id"],
            "created": not state_exists,
            "repository": str(root / "repository"),
            "runtime": str(root / "runtime.db"),
            "state": str(state_path),
            "remote_changes": False,
        }
        return result
    except (OSError, ValueError, RepositoryError) as exc:
        return {
            "status": "error",
            "stage": "install",
            "message": str(exc),
            "action": "Fix the local install destination or state file and rerun bootstrap. Existing state was not reset.",
        }


# A concise alias for application code that already provides install context.
bootstrap = bootstrap_install


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Install Agent Memory Hub from a source checkout")
    parser.add_argument("destination", help="Application data directory, for example ~/.agent-memory")
    parser.add_argument("--init-only", action="store_true", help="Initialize data without creating a virtual environment")
    args = parser.parse_args()
    if args.init_only:
        result = bootstrap_install(args.destination)
        print(json_output(result))
        return 0 if result["status"] == "ok" else 1
    readiness = preflight()
    if readiness["status"] != "ok":
        print(json_output(readiness))
        return 1
    project = Path(__file__).resolve().parents[1]
    destination = Path(args.destination).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    environment = destination / ".venv"
    try:
        if not environment.exists():
            subprocess.run([sys.executable, "-m", "venv", str(environment)], check=True)
        python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        subprocess.run([str(python), "-m", "pip", "install", "-e", str(project)], check=True)
        result = subprocess.run(
            [str(python), "-m", "memhub.cli", "--home", str(destination), "--json", "init"],
            check=True,
            text=True,
            capture_output=True,
        )
        print(json_output({"status": "ok", "home": str(destination), "python": str(python), "result": json.loads(result.stdout)}))
        print(f"下一步：{environment / 'bin' / 'mem'} --home {destination} setup")
        return 0
    except (OSError, subprocess.CalledProcessError) as exc:
        print(json_output({"status": "error", "stage": "dependency_install", "message": str(exc), "action": "Fix the reported dependency or permission issue and rerun; existing data is preserved."}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

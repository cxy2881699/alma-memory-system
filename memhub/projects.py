"""Project identity from the agent's working folder.

Resolution order: a `.agent-memory.json` marker, then the Git repository (its remote is the
cross-device identity), then the folder itself. Home and filesystem roots are not projects.
"""
from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .models import ProjectProfile, stable_id
from .repository import GitMemoryRepository

MARKER = ".agent-memory.json"


def normalize_remote(remote: str) -> str:
    remote = remote.strip()
    if "://" not in remote and "@" in remote:
        user_host, separator, path = remote.partition(":")
        if separator and "/" not in user_host:
            remote = f"ssh://{user_host}/{path}"

    def clean_path(path: str) -> str:
        return path.removesuffix("/").removesuffix(".git")

    parsed = urlsplit(remote)
    if not parsed.scheme or not parsed.netloc:
        return clean_path(remote)
    # Userinfo, queries, and fragments are not project identity and may contain credentials.
    # Only the scheme and host are case-insensitive; repository paths retain their case.
    netloc = parsed.netloc.rsplit("@", 1)[-1].lower()
    return urlunsplit((parsed.scheme.lower(), netloc, clean_path(parsed.path), "", ""))


def _git(cwd: Path, *args: str) -> str:
    try:
        result = subprocess.run(["git", "-C", str(cwd), *args], text=True, capture_output=True, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


class ProjectRegistry:
    def __init__(self, repository: GitMemoryRepository, device_id: str, home: Path | None = None):
        self.repository = repository
        self.device_id = device_id
        self.os_home = (home or Path.home()).resolve()
        self._cache: dict[str, tuple[tuple[str, str, str, str] | None, ProjectProfile | None]] = {}
        self._lock = threading.Lock()

    def identify(self, cwd: str) -> tuple[str, str, str, str] | None:
        """Return (project_id, name, root, source) for a folder without touching the repository."""
        if not cwd:
            return None
        try:
            folder = Path(cwd).expanduser().resolve()
        except OSError:
            return None
        if folder in (self.os_home, Path(folder.anchor)) or not folder.is_dir():
            return None
        for parent in [folder, *folder.parents]:
            if parent == self.os_home or parent == Path(parent.anchor):
                break
            marker = parent / MARKER
            if marker.is_file():
                try:
                    data = json.loads(marker.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = {}
                name = str(data.get("project") or data.get("name") or parent.name)
                return str(data.get("project_id") or stable_id("proj", f"named:{name.lower()}")), name, str(parent), "marker"
        top = _git(folder, "rev-parse", "--show-toplevel")
        if top:
            root = Path(top).resolve()
            remote = _git(root, "config", "--get", "remote.origin.url")
            if remote:
                return stable_id("proj", normalize_remote(remote)), root.name, str(root), "git"
            return stable_id("proj", self.device_id, str(root)), root.name, str(root), "git"
        return stable_id("proj", self.device_id, str(folder)), folder.name, str(folder), "folder"

    def resolve(self, cwd: str) -> ProjectProfile | None:
        with self._lock:
            # Identity is cheap compared with repository writes and must be checked on every resolve:
            # markers and Git remotes can change while the Hub is running.
            identity = self.identify(cwd)
            cached = self._cache.get(cwd)
            if cached is not None and cached[0] == identity:
                return cached[1]
            # A known folder wins over a new guess, except when an existing cached identity was
            # explicitly changed by editing its marker or remote.
            known = self._longest_alias(cwd) if identity and cached is None else None
            if known is not None and known[0].project_id != identity[0] and (
                len(known[1]) >= len(identity[2]) or identity[3] == "folder"
            ):
                project = known[0]
            else:
                project = self._ensure(*identity[:3]) if identity else None
            self._cache[cwd] = (identity, project)
            return project

    def _ensure(self, project_id: str, name: str, root: str) -> ProjectProfile:
        with self.repository.transaction():
            return self._ensure_locked(project_id, name, root)

    def _ensure_locked(self, project_id: str, name: str, root: str) -> ProjectProfile:
        project = self.repository.get_project(project_id)
        changed = False
        if project is None:
            project = ProjectProfile(project_id=project_id, name=name, space=f"project/{project_id}")
            changed = True
        remote = _git(Path(root), "config", "--get", "remote.origin.url")
        if remote and normalize_remote(remote) not in project.remotes:
            project.remotes.append(normalize_remote(remote))
            changed = True
        aliases = project.aliases.setdefault(self.device_id, [])
        if root not in aliases:
            aliases.append(root)
            changed = True
        if changed:
            self.repository.put_project(project)
            self.repository.commit(f"Project {name}", trailers={"Project": project_id})
        return project

    def merge_alias(self, project_id: str, folder: str) -> ProjectProfile:
        """Attach another folder (e.g. on a second device) to an existing project."""
        with self.repository.transaction():
            project = self.repository.get_project(project_id)
            if project is None:
                raise KeyError(project_id)
            folder = str(Path(folder).expanduser().resolve())
            aliases = project.aliases.setdefault(self.device_id, [])
            if folder not in aliases:
                aliases.append(folder)
                self.repository.put_project(project)
                self.repository.commit(f"Attach folder to project {project.name}", trailers={"Project": project_id})
        self._cache.clear()
        return project

    def _marker(self, cwd: str) -> tuple[str, dict[str, Any]]:
        """Return the effective privacy mode and the marker document for this folder."""
        if not cwd:
            return "normal", {}
        try:
            folder = Path(cwd).expanduser().resolve()
        except OSError:
            return "incognito", {}
        for parent in [folder, *folder.parents]:
            marker = parent / MARKER
            if marker.is_file():
                try:
                    data = json.loads(marker.read_text(encoding="utf-8"))
                    if not isinstance(data, dict):
                        return "incognito", {}
                    value = str(data.get("privacy", "")).strip().lower()
                except (OSError, ValueError, AttributeError):
                    return "incognito", {}
                if value in {"", "normal"}:
                    return "normal", data
                # Unknown settings fail closed just like malformed or unreadable markers.
                return {"off": "incognito", "local": "local_only"}.get(value, "incognito"), data
            if parent == self.os_home or parent == Path(parent.anchor):
                break
        return "normal", {}

    def privacy(self, cwd: str) -> str:
        """`.agent-memory.json` may set "privacy": "off" (never capture) or "local" (never leaves this device)."""
        return self._marker(cwd)[0]

    def embedding_policy(self, cwd: str) -> str:
        """How the query and memories in this folder may be embedded.

        A private folder defaults to local-only embedding: if the configured provider is remote,
        vector recall is skipped instead of sending the text out. `"embedding": "remote"` is an
        explicit per-folder opt-in; `"skip"` disables the vector route entirely.
        """
        mode, data = self._marker(cwd)
        value = str(data.get("embedding", "")).strip().lower()
        if value in {"inherit", "local", "remote", "skip"}:
            return value
        return "local" if mode in {"incognito", "local_only"} else "inherit"

    def _longest_alias(self, cwd: str) -> tuple[ProjectProfile, str] | None:
        folder = str(Path(cwd).expanduser().resolve())
        best: tuple[ProjectProfile, str] | None = None
        for project in self.repository.list_projects():
            for path in project.aliases.get(self.device_id, []):
                if (folder == path or folder.startswith(path.rstrip("/") + "/")) and (best is None or len(path) > len(best[1])):
                    best = (project, path)
        return best

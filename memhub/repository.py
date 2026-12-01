from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .models import (
    AgentProfile,
    CognitiveCommit,
    Entity,
    EntityRelation,
    Episode,
    Memory,
    MemoryRevision,
    ProjectProfile,
    SourceEvent,
    iso_now,
)

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@/:+-]*$")
SYSTEM_AUTHOR = "memory-hub"
# Created identically by every fresh install; the remote copy always wins when joining.
SCAFFOLD_FILES = {"README.md", ".gitignore", "schema/version.json"}
PRIVATE_DIRS = ("private_events", "private_memories", "private_revisions", "private_commits", "private_deprecations",
                "private_entities", "private_episodes", "private_relations", "private_blobs")


class WriteLock:
    """Re-entrant within a process, exclusive across processes (the Hub service and `mem` commands)."""

    def __init__(self, path: Path):
        self.path = path
        self._rlock = threading.RLock()
        self._depth = 0
        self._file = None

    def __enter__(self) -> "WriteLock":
        self._rlock.acquire()
        if self._depth == 0:
            try:
                import fcntl

                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._file = open(self.path, "a")
                fcntl.flock(self._file, fcntl.LOCK_EX)
            except ImportError:  # Windows: in-process locking only
                self._file = None
        self._depth += 1
        return self

    def __exit__(self, *exc) -> None:
        self._depth -= 1
        if self._depth == 0 and self._file is not None:
            import fcntl

            fcntl.flock(self._file, fcntl.LOCK_UN)
            self._file.close()
            self._file = None
        self._rlock.release()


class RepositoryError(RuntimeError):
    pass


class SyncConflict(RepositoryError):
    pass


def _safe(value: str) -> str:
    if not _ID.match(value or "") or ".." in value or value.startswith("/"):
        raise ValueError(f"Unsafe repository identifier: {value!r}")
    return value


def _path_part(value: str) -> str:
    """Session ids and agent ids become directory names; keep them filesystem-safe."""
    return re.sub(r"[^A-Za-z0-9_.@+-]", "_", value)[:120] or "_"


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def public_remote(url: str) -> str:
    try:
        parsed = urlsplit(url)
        if parsed.scheme and parsed.hostname:
            host = parsed.hostname
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            port = f":{parsed.port}" if parsed.port else ""
            return urlunsplit((parsed.scheme, host + port, parsed.path, "", ""))
    except ValueError:
        pass
    return url.split("@")[-1] if "@" in url else url


def author_email(author: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.+-]", ".", author) + "@agent-memory.local"


class GitMemoryRepository:
    """The Git worktree is the complete, durable memory. Indexes are rebuilt from it."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self._lock = WriteLock(self.root.parent / f".{self.root.name}.lock")

    def transaction(self) -> WriteLock:
        """Hold while reading, changing and committing files so concurrent writers never interleave."""
        return self._lock

    # ------------------------------------------------------------------ setup / git
    def initialize(self, remote: str | None = None) -> None:
        with self._lock:
            for directory in ("events", "memories", "revisions", "entities", "episodes", "relations", "commits", "agents",
                              "projects", "deprecations/events", "schema", "blobs"):
                (self.root / directory).mkdir(parents=True, exist_ok=True)
            self._write_if_missing(self.root / "schema/version.json", {"format": "agent-memory", "version": "0.3", "updated_at": iso_now()})
            self._write_if_missing(
                self.root / "README.md",
                "# Agent Memory\n\n"
                "User-owned memory repository written by Agent Memory Hub.\n\n"
                "- `events/<agent@device>/<session>/` raw conversation turns (never rewritten)\n"
                "- `memories/` current memories; `revisions/` every version of every memory\n"
                "- `entities/` people, projects, modules and tools that memories are about (graph nodes)\n"
                "- `episodes/` processes over several turns: goal, ordered steps, outcome\n"
                "- `relations/` subject —predicate→ object between entities, with validity dates\n"
                "- `commits/` cognitive commits; `deprecations/` deprecated sources\n\n"
                "Commit authors are `agent@device`, so `git log --author=claude-code@macmini` shows what that agent changed.\n"
                "Do not store API keys or tokens here.\n",
                text=True,
            )
            self._repair_gitignore()
            self._migrate_private_deprecations()
            if not (self.root / ".git").exists():
                self._git("init", "-b", "main")
            self._git("config", "user.name", SYSTEM_AUTHOR)
            self._git("config", "user.email", author_email(SYSTEM_AUTHOR))
            if remote:
                self.set_remote(remote)
            self.commit("Initialize memory repository" if not self.head() else "Checkpoint local memory state")

    def _write_if_missing(self, path: Path, value, text: bool = False) -> None:
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        if text:
            path.write_text(str(value), encoding="utf-8")
        else:
            self._atomic_json(path, value)

    def _repair_gitignore(self) -> None:
        """Append hub-owned private rules without replacing user-authored rules."""
        path = self.root / ".gitignore"
        original = path.read_text(encoding="utf-8") if path.exists() else ".DS_Store\n*.tmp\n"
        rules = {line.strip() for line in original.splitlines()}
        missing = [f"{directory}/" for directory in PRIVATE_DIRS
                   if f"{directory}/" not in rules and f"/{directory}/" not in rules]
        if not path.exists() or missing:
            updated = original
            if updated and not updated.endswith(("\n", "\r")):
                updated += "\n"
            updated += "".join(f"{rule}\n" for rule in missing)
            path.write_text(updated, encoding="utf-8")

    def _migrate_private_deprecations(self) -> None:
        """Move legacy public deprecation records for local-only events out of Git."""
        public = self.root / "deprecations/events"
        private = self.root / "private_deprecations/events"
        for path in public.glob("*.json"):
            try:
                event = self.get_event(path.stem)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            if event is None or event.privacy_mode != "local_only":
                continue
            private.mkdir(parents=True, exist_ok=True)
            destination = private / path.name
            if destination.exists():
                path.unlink()
            else:
                os.replace(path, destination)

    @staticmethod
    def _atomic_json(path: Path, value) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        data = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def _git(self, *args: str, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(["git", *args], cwd=self.root, text=True, capture_output=True, timeout=timeout, check=False)
        if check and result.returncode:
            raise RepositoryError((result.stderr or result.stdout).strip())
        return result

    def head(self) -> str:
        result = self._git("rev-parse", "HEAD", check=False)
        return result.stdout.strip() if result.returncode == 0 else ""

    def changed_paths(self, since: str) -> list[str] | None:
        """Files changed between `since` and HEAD; None when `since` is not an ancestor (history rewritten)."""
        if not since or self._git("merge-base", "--is-ancestor", since, "HEAD", check=False).returncode:
            return None
        return [p for p in self._git("diff", "--name-only", since, "HEAD").stdout.splitlines() if p]

    def set_remote(self, url: str) -> None:
        exists = self._git("remote", "get-url", "origin", check=False)
        self._git("remote", "set-url" if exists.returncode == 0 else "add", "origin", url)

    def check_remote(self) -> dict:
        """Can this machine reach and authenticate to the remote? Never prints credentials."""
        if not self.remote_url():
            return {"ok": False, "error": "还没有设置远端仓库"}
        result = self._git("ls-remote", "--heads", "origin", check=False, timeout=30)
        if result.returncode == 0:
            return {"ok": True, "empty": not result.stdout.strip()}
        text = (result.stderr or result.stdout).strip()
        return {"ok": False, "error": re.sub(r"://[^/@\s]+@", "://***@", text)[:500]}

    def remote_url(self) -> str:
        result = self._git("remote", "get-url", "origin", check=False)
        return result.stdout.strip() if result.returncode == 0 else ""

    def commit(self, message: str, author: str | None = None, trailers: dict[str, str] | None = None) -> str:
        """Commit everything staged; the author records which agent@device made the change."""
        with self._lock:
            self._git("add", "-A")
            if self._git("diff", "--cached", "--quiet", check=False).returncode == 0:
                return self.head()
            body = message
            if trailers:
                body += "\n\n" + "\n".join(f"{k}: {v}" for k, v in trailers.items() if v)
            args = ["commit", "-q", "-m", body]
            if author:
                args += ["--author", f"{author} <{author_email(author)}>"]
            self._git(*args)
            return self.head()

    # ------------------------------------------------------------------ sync
    def local_sync_status(self) -> dict:
        """Ahead/behind against the last fetched remote ref; never touches the network."""
        remote = self.remote_url()
        status = {"remote": public_remote(remote), "head": self.head(), "ahead": 0, "behind": 0,
                  "state": "not_configured" if not remote else "unknown"}
        if remote and self.head():
            counts = self._git("rev-list", "--left-right", "--count", "HEAD...origin/main", check=False)
            if counts.returncode == 0:
                ahead, behind = (int(x) for x in counts.stdout.split())
                status.update(ahead=ahead, behind=behind)
                status["state"] = "conflict" if ahead and behind else "pending" if ahead or behind else "synced"
            else:
                status["state"] = "pending"
        return status

    def pull(self) -> dict:
        """Fetch and rebase local commits on top of the remote. Returns whether HEAD changed."""
        with self._lock:
            self.commit("Checkpoint local memory state")
            if not self.remote_url():
                return {"state": "not_configured", "changed": False}
            before = self.head()
            fetch = self._git("fetch", "origin", check=False, timeout=120)
            if fetch.returncode:
                return {"state": "offline", "changed": False, "last_error": (fetch.stderr or fetch.stdout).strip()[:500]}
            if self._git("rev-parse", "--verify", "origin/main", check=False).returncode:
                return {**self.local_sync_status(), "changed": False}
            if self._git("merge-base", "HEAD", "origin/main", check=False).returncode:
                self._join_remote_history()
                return {**self.local_sync_status(), "changed": True, "joined": True}
            pull = self._git("rebase", "origin/main", check=False, timeout=120)
            if pull.returncode:
                self._git("rebase", "--abort", check=False)
                raise SyncConflict("Remote changes conflict with local memory; local changes were preserved. "
                                   + (pull.stderr or pull.stdout).strip()[:500])
            return {**self.local_sync_status(), "changed": self.head() != before}

    def _join_remote_history(self) -> None:
        """A new device joining an existing memory repository: adopt the remote history and
        re-apply files that only exist locally (e.g. this device's agent identities)."""
        local_files = [p for p in self._git("ls-files", "-z").stdout.split("\0") if p and p not in SCAFFOLD_FILES]
        keep: dict[str, bytes] = {}
        for path in local_files:
            if self._git("cat-file", "-e", f"origin/main:{path}", check=False).returncode:
                keep[path] = (self.root / path).read_bytes()
        self._git("reset", "-q", "--hard", "origin/main")
        for path, data in keep.items():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        self._git("branch", "-q", "--set-upstream-to=origin/main", "main", check=False)
        self.commit("Join existing memory repository", trailers={"Files": str(len(keep))})

    def push(self) -> dict:
        with self._lock:
            self.commit("Checkpoint local memory state")
            if not self.remote_url():
                return {"state": "not_configured"}
            push = self._git("push", "-u", "origin", "main", check=False, timeout=120)
            if push.returncode:
                text = (push.stderr or push.stdout).strip()
                if "rejected" in text or "non-fast-forward" in text:
                    raise SyncConflict("Remote has newer memory; pull first. " + text[:500])
                return {"state": "offline", "last_error": text[:500]}
            return self.local_sync_status()

    def sync(self) -> dict:
        pulled = self.pull()
        if pulled.get("state") == "offline":
            return pulled
        result = self.push()
        result["changed"] = pulled.get("changed", False)
        return result

    # ------------------------------------------------------------------ events
    def _event_path(self, event: SourceEvent) -> Path:
        base = "private_events" if event.privacy_mode == "local_only" else "events"
        return (self.root / base / _path_part(event.agent_id) / _path_part(event.session_id)
                / f"{_safe(event.event_id)}@{event.revision}.json")

    def put_event(self, event: SourceEvent) -> None:
        event.with_hash()
        self._atomic_json(self._event_path(event), event)

    # ------------------------------------------------------------------ tool output blobs
    # A long tool output lives in its own compressed file so a turn's JSON stays small to diff and index.
    def _blob_path(self, digest: str, private: bool) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"invalid blob id: {digest!r}")
        return self.root / ("private_blobs" if private else "blobs") / digest[:2] / f"{digest}.zst"

    def put_blob(self, text: str, private: bool) -> str:
        import zstandard

        data = text.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        path = self._blob_path(digest, private)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(zstandard.ZstdCompressor(level=10).compress(data))
            os.replace(tmp, path)
        return digest

    def get_blob(self, digest: str) -> str | None:
        import zstandard

        for private in (False, True):
            path = self._blob_path(digest, private)
            if path.exists():
                return zstandard.ZstdDecompressor().decompress(path.read_bytes()).decode("utf-8")
        return None

    def offload_tool_results(self, event: SourceEvent, threshold_bytes: int) -> None:
        """Move tool outputs larger than the threshold into blobs; the event keeps their id and length."""
        tools = []
        for tool in event.tools:
            result = tool.get("result")
            if isinstance(result, str) and len(result.encode("utf-8")) > threshold_bytes:
                digest = self.put_blob(result, private=event.privacy_mode == "local_only")
                tool = {**{k: v for k, v in tool.items() if k != "result"}, "result_blob": digest, "result_chars": len(result)}
            tools.append(tool)
        event.tools = tools

    def resolved_tools(self, event: SourceEvent) -> list[dict]:
        """The event's tools with blob-stored outputs read back; a missing blob reads as empty."""
        resolved = []
        for tool in event.tools:
            if tool.get("result_blob"):
                tool = {**tool, "result": self.get_blob(str(tool["result_blob"])) or ""}
            resolved.append(tool)
        return resolved

    def get_event(self, event_id: str, revision: int | None = None) -> SourceEvent | None:
        safe = _safe(event_id)
        matches: list[Path] = []
        for base in ("events", "private_events"):
            matches.extend((self.root / base).glob(f"*/*/{safe}@*.json"))
        if revision is not None:
            matches = [p for p in matches if p.stem.endswith(f"@{revision}")]
        if not matches:
            return None
        path = max(matches, key=lambda p: int(p.stem.rsplit("@", 1)[1]))
        return SourceEvent.model_validate(_read_json(path))

    def list_events(self) -> list[SourceEvent]:
        events = []
        for base in ("events", "private_events"):
            for path in (self.root / base).glob("*/*/*.json"):
                events.append(SourceEvent.model_validate(_read_json(path)))
        return sorted(events, key=lambda e: (e.occurred_at, e.agent_id, e.session_id, e.turn_index, e.revision))

    def put_event_deprecation(self, event_id: str, reason: str, actor: str) -> None:
        safe_id = _safe(event_id)
        event = self.get_event(safe_id)
        local_only = bool(event and event.privacy_mode == "local_only")
        base = "private_deprecations/events" if local_only else "deprecations/events"
        stale_base = "deprecations/events" if local_only else "private_deprecations/events"
        with self._lock:
            self._atomic_json(self.root / base / f"{safe_id}.json",
                              {"event_id": event_id, "reason": reason, "actor": actor, "created_at": iso_now()})
            (self.root / stale_base / f"{safe_id}.json").unlink(missing_ok=True)

    def deprecated_events(self) -> set[str]:
        paths = []
        for base in ("deprecations/events", "private_deprecations/events"):
            paths.extend((self.root / base).glob("*.json"))
        return {p.stem for p in paths}

    # ------------------------------------------------------------------ memories
    def _memory_path(self, memory: Memory) -> Path:
        return self.root / ("memories" if memory.sync_remote else "private_memories") / f"{_safe(memory.id)}.json"

    def put_memory(self, memory: Memory) -> None:
        current = self._memory_path(memory)
        opposite_base = "private_memories" if memory.sync_remote else "memories"
        stale = self.root / opposite_base / f"{_safe(memory.id)}.json"
        with self._lock:
            self._atomic_json(current, memory)
            stale.unlink(missing_ok=True)

    def get_memory(self, memory_id: str) -> Memory | None:
        for base in ("memories", "private_memories"):
            path = self.root / base / f"{_safe(memory_id)}.json"
            if path.exists():
                return Memory.model_validate(_read_json(path))
        return None

    def list_memories(self) -> list[Memory]:
        memories = []
        for base in ("memories", "private_memories"):
            memories.extend(Memory.model_validate(_read_json(p)) for p in sorted((self.root / base).glob("*.json")))
        return memories

    def put_revision(self, revision: MemoryRevision) -> None:
        base = "revisions" if revision.memory.sync_remote else "private_revisions"
        self._atomic_json(self.root / base / _safe(revision.memory_id) / f"{revision.revision}.json", revision)

    def list_revisions(self, memory_id: str) -> list[MemoryRevision]:
        paths = []
        for base in ("revisions", "private_revisions"):
            paths.extend((self.root / base / _safe(memory_id)).glob("*.json"))
        return sorted((MemoryRevision.model_validate(_read_json(p)) for p in paths), key=lambda r: r.revision)

    # Entities, episodes and entity relations: one JSON file each, under `<kind>/` or `private_<kind>/`.
    def _put_object(self, kind: str, obj) -> None:
        base, stale = (kind, f"private_{kind}") if obj.sync_remote else (f"private_{kind}", kind)
        with self._lock:
            self._atomic_json(self.root / base / f"{_safe(obj.id)}.json", obj)
            (self.root / stale / f"{_safe(obj.id)}.json").unlink(missing_ok=True)

    def _get_object(self, kind: str, object_id: str, model):
        for base in (kind, f"private_{kind}"):
            path = self.root / base / f"{_safe(object_id)}.json"
            if path.exists():
                return model.model_validate(_read_json(path))
        return None

    def _list_objects(self, kind: str, model) -> list:
        return [model.model_validate(_read_json(p)) for base in (kind, f"private_{kind}") for p in sorted((self.root / base).glob("*.json"))]

    def put_entity(self, entity: Entity) -> None:
        self._put_object("entities", entity)

    def get_entity(self, entity_id: str) -> Entity | None:
        return self._get_object("entities", entity_id, Entity)

    def list_entities(self) -> list[Entity]:
        return self._list_objects("entities", Entity)

    def put_episode(self, episode: Episode) -> None:
        self._put_object("episodes", episode)

    def get_episode(self, episode_id: str) -> Episode | None:
        return self._get_object("episodes", episode_id, Episode)

    def list_episodes(self) -> list[Episode]:
        return self._list_objects("episodes", Episode)

    def put_relation(self, relation: EntityRelation) -> None:
        self._put_object("relations", relation)

    def get_relation(self, relation_id: str) -> EntityRelation | None:
        return self._get_object("relations", relation_id, EntityRelation)

    def list_relations(self) -> list[EntityRelation]:
        return self._list_objects("relations", EntityRelation)

    def put_commit(self, commit: CognitiveCommit) -> None:
        base = "commits" if commit.sync_remote else "private_commits"
        self._atomic_json(self.root / base / f"{_safe(commit.id)}.json", commit)

    def recent_commits(self, limit: int = 30) -> list[CognitiveCommit]:
        """Newest cognitive commits that changed at least one memory."""
        paths = [p for base in ("commits", "private_commits") for p in (self.root / base).glob("*.json")]
        paths.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        found: list[CognitiveCommit] = []
        for path in paths:
            commit = CognitiveCommit.model_validate(_read_json(path))
            if commit.memory_ids or commit.episode_ids or commit.relation_ids:
                found.append(commit)
                if len(found) >= limit:
                    break
        return found

    def get_commit(self, commit_id: str) -> CognitiveCommit | None:
        for base in ("commits", "private_commits"):
            path = self.root / base / f"{_safe(commit_id)}.json"
            if path.exists():
                return CognitiveCommit.model_validate(_read_json(path))
        return None

    # ------------------------------------------------------------------ agents / projects
    def put_agent(self, agent: AgentProfile) -> None:
        self._atomic_json(self.root / "agents" / f"{_safe(agent.agent_id)}.json", agent)

    def get_agent(self, agent_id: str) -> AgentProfile | None:
        path = self.root / "agents" / f"{_safe(agent_id)}.json"
        return AgentProfile.model_validate(_read_json(path)) if path.exists() else None

    def list_agents(self) -> list[AgentProfile]:
        return [AgentProfile.model_validate(_read_json(p)) for p in sorted((self.root / "agents").glob("*.json"))]

    def put_project(self, project: ProjectProfile) -> None:
        self._atomic_json(self.root / "projects" / f"{_safe(project.project_id)}.json", project)

    def get_project(self, project_id: str) -> ProjectProfile | None:
        path = self.root / "projects" / f"{_safe(project_id)}.json"
        return ProjectProfile.model_validate(_read_json(path)) if path.exists() else None

    def list_projects(self) -> list[ProjectProfile]:
        return [ProjectProfile.model_validate(_read_json(p)) for p in sorted((self.root / "projects").glob("*.json"))]

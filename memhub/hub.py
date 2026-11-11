"""Memory Hub: one per device, shared by every connected agent."""
from __future__ import annotations

import glob
import json
import os
import re
import secrets
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from .cognitive import Cognition, CognitiveError
from .defaults import HUB_URL
from .embeddings import Embedder, EmbeddingStore
from .graph import GraphIndex
from .index import LocalIndex
from .model_gateway import PRESETS, ModelGateway
from .neo4jd import Neo4jRuntime
from .models import RECALLABLE, AgentProfile, Memory, MemoryStatus, SourceEvent, iso_now, stable_id, utcnow
from .projects import ProjectRegistry
from .recall import (Recaller, VectorQuery, episode_line, evidence_block, fit, is_deep, memory_line, raw_line,
                     relation_line, wrap)
from .repository import GitMemoryRepository, SyncConflict, public_remote
from .runtime import RuntimeStore
from .text import relevance, strip_memory_context, terms, truncate
from .transcripts import PARSERS, transcript_globs

AGENT_KINDS = ("claude", "codex", "cursor", "openclaw", "dsh", "cli", "generic")


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9_.-]+", "-", value.strip().lower()).strip("-.") or "agent"


def default_device_name() -> str:
    return slug(socket.gethostname().split(".")[0]) or "device"


class MemoryHub:
    def __init__(self, home: str | Path, os_home: str | Path | None = None):
        self.home = Path(home).expanduser().resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        self.os_home = Path(os_home or Path.home()).expanduser().resolve()
        self.repository = GitMemoryRepository(self.home / "repository")
        self.runtime = RuntimeStore(self.home / "runtime.db")
        self.neo4j = Neo4jRuntime(self.home, self.runtime)
        self.index = self._open_index()
        self.gateway = ModelGateway(self.runtime)
        self.recaller = Recaller(self.index)
        self.device_id = self.runtime.get_config("device_id") or stable_id("dev", secrets.token_hex(8), length=12)
        self.runtime.set_config("device_id", self.device_id)
        if not self.runtime.get_config("device_name"):
            self.runtime.set_config("device_name", default_device_name())
        self.cognition = Cognition(self.repository, self.index, self.gateway, self.runtime, self.recaller, self.home,
                                   system_author=f"memory-hub@{self.device_name}")
        self.projects = ProjectRegistry(self.repository, self.device_id, self.os_home)
        self.vectors = EmbeddingStore(self.home / "embeddings.db")
        self.embedder = Embedder(self.gateway, self.vectors, int(self.runtime.settings()["embedding"]["dimensions"]))
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="memhub-embed")
        self.cognition.vector_for_text = self._vector_for_text
        self.cognition.vector_for_memory = self._vector_for_memory

    def _open_index(self) -> LocalIndex | GraphIndex:
        """Neo4j is the working store; the embedded index only keeps the Hub usable while Neo4j is down."""
        if self.neo4j.configured():
            try:
                self.neo4j.start()
                return GraphIndex(self.neo4j.driver(), self.neo4j.database)
            except Exception as exc:
                self.runtime.audit("graph.unavailable", {"error": f"{type(exc).__name__}: {exc}"[:300]})
        return LocalIndex(self.home / "index.db")

    # ------------------------------------------------------------------ vectors
    def _vector_query(self, vector) -> VectorQuery:
        es = self.runtime.settings()["embedding"]
        return VectorQuery(vector, self.embedder.memory_lookup(), float(es["min_similarity"]), float(es["full_similarity"]))

    def _embedding_mode(self, policy: str) -> str:
        """network = call the configured provider; cache = local cache only; off = no vector route."""
        if not self.embedder.configured() or policy == "skip":
            return "off"
        if policy == "remote":
            return "network"
        if policy == "local":
            return "network" if self.embedder.is_local() else "cache"
        return "network"

    def _cached_query(self, text: str) -> VectorQuery | None:
        """A previously cached vector, without any network call or new text to embed."""
        try:
            cached = self.embedder.cached(text[:4000])
        except Exception:
            return None
        return self._vector_query(cached) if cached is not None else None

    def _vector_for_text(self, text: str, policy: str = "inherit") -> VectorQuery | None:
        """Embed text when the folder's policy allows it. None means recall stays lexical/entity-only."""
        mode = self._embedding_mode(policy)
        if mode == "off":
            return None
        if mode == "cache":
            # A cached query vector is already on this machine; using it sends nothing.
            return self._cached_query(text)
        try:
            return self._vector_query(self.embedder.embed(text[:4000]))
        except Exception as exc:
            self.runtime.audit("embedding.failed", {"error": f"{type(exc).__name__}: {exc}"[:200]})
            return None

    def _vector_for_memory(self, memory: Memory) -> VectorQuery | None:
        """Cache only: the memory's own stored vector."""
        if not self.embedder.configured():
            return None
        stored = self.embedder.memory_lookup()(memory)
        return self._vector_query(stored) if stored is not None else None

    def embed_backfill(self, limit: int | None = None) -> int:
        """Compute vectors for memories that do not have one yet (runs in the background worker).

        Only model calls count toward the limit; vectors already in the cache are free."""
        if not self.embedder.configured():
            return 0
        limit = limit or int(self.runtime.settings()["embedding"]["backfill_batch"])
        statuses = [s.value for s in RECALLABLE]
        lookup = self.embedder.memory_lookup()
        calls = 0
        def allowed(memory: Memory) -> bool:
            policy = memory.embedding_policy
            if policy == "inherit" and not memory.sync_remote:
                policy = "local"
            return self._embedding_mode(policy) == "network"

        if not self.index.graph:
            for memory in self.index.recallable_memories(None, statuses):
                if calls >= limit:
                    break
                if lookup(memory) is None and allowed(memory):
                    try:
                        self.embedder.embed_memory(memory)
                        calls += 1
                    except Exception as exc:
                        self.runtime.audit("embedding.failed", {"error": f"{type(exc).__name__}: {exc}"[:200]})
                        break
            return calls
        model, dims = self.embedder.model_id(), self.embedder.dimensions
        # A memory waiting for a local-only vector must not block the rest of the queue: ask the
        # index only for policies this embedder may serve, then re-check each memory body.
        policies = ["inherit", "remote"] + (["local"] if self.embedder.is_local() else [])
        while calls < limit:
            missing = [m for m in self.index.memories_missing_vector(statuses, 200, policies=policies) if allowed(m)]
            if not missing:
                break
            vectors: dict[str, Any] = {}
            for memory in missing:
                stored = lookup(memory)
                if stored is None and calls < limit:
                    try:
                        stored = self.embedder.embed_memory(memory)
                        calls += 1
                    except Exception as exc:
                        self.runtime.audit("embedding.failed", {"error": f"{type(exc).__name__}: {exc}"[:200]})
                        calls = limit
                if stored is not None:
                    vectors[memory.id] = stored
            if vectors:
                self.index.set_memory_vectors(vectors, model, dims)
            if len(vectors) < len(missing) or calls >= limit:
                break
        return calls

    def _late_vector_recall(self, future, agent_id: str, session_id: str, prompt: str, spaces: list[str]) -> None:
        """The query vector arrived after the turn started: queue what only vectors found for the next tool call."""
        try:
            vector = future.result()
        except Exception:
            return
        rs = self.runtime.settings()["recall"]
        key = f"{agent_id}|{session_id}"
        seen = self.runtime.delivered_recently(key, rs["dedup_hours"] * 3600)
        hits = [h for h in self.recaller.search(prompt[:4000], spaces, limit=rs["max_items"], min_relevance=rs["min_relevance"],
                                                exclude=seen, vector=self._vector_query(vector))
                if h.reasons and h.reasons[0] == "vector"]
        if hits:
            lines = fit([memory_line(h.memory) for h in hits], rs["max_chars"])
            if lines:
                self.runtime.put_pending_context(key, "\n".join(lines))

    # ------------------------------------------------------------------ lifecycle
    @property
    def device_name(self) -> str:
        return self.runtime.get_config("device_name") or default_device_name()

    def set_device_name(self, name: str) -> str:
        self.runtime.set_config("device_name", slug(name))
        self.cognition.system_author = f"memory-hub@{self.device_name}"
        return self.device_name

    @property
    def hub_url(self) -> str:
        return self.runtime.get_config("hub_url") or HUB_URL

    def set_hub_url(self, url: str) -> str:
        url = url.strip().rstrip("/")
        if not url:
            raise ValueError("hub_url must not be empty")
        self.runtime.set_config("hub_url", url)
        return self.hub_url

    def initialize(self, remote: str | None = None) -> None:
        self.runtime.recover_stale_jobs()
        self.repository.initialize(remote)
        self._catch_up()

    # Paths whose content lives in the index; agent, project and schema files do not.
    INDEXED_PATHS = ("events/", "private_events/", "memories/", "private_memories/", "entities/", "private_entities/",
                     "commits/", "private_commits/", "deprecations/", "private_deprecations/")

    def _catch_up(self) -> None:
        """Bring the index up to Git HEAD; rebuild only when indexed content changed since the watermark."""
        head = self.repository.head()
        if self.index.generation and self.index.watermark != head:
            changed = self.repository.changed_paths(self.index.watermark)
            if changed is not None and not any(p.startswith(self.INDEXED_PATHS) for p in changed):
                self.index.set_watermark(head)
        if not self.index.generation or self.index.watermark != head:
            self.rebuild()
        if self.index.graph and self.embedder.configured():
            self.index.ensure_vector_index(self.embedder.model_id(), self.embedder.dimensions)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.embedder.close()
        self.vectors.close()
        self.index.close()
        self.runtime.close()

    # ------------------------------------------------------------------ agents
    def register_agent(self, name: str, kind: str = "generic") -> dict[str, Any]:
        """Idempotent: the same name on the same device keeps its identity and token."""
        agent_name = slug(name or kind)
        agent_id = f"{agent_name}@{self.device_name}"
        with self.repository.transaction():
            profile = self.repository.get_agent(agent_id)
            if profile is None or profile.disabled:
                profile = AgentProfile(agent_id=agent_id, name=agent_name, kind=kind if kind in AGENT_KINDS else "generic",
                                       device_id=self.device_id, device_name=self.device_name)
                self.repository.put_agent(profile)
                self.repository.commit(f"接入 {agent_id}", author=agent_id)
        token = self.runtime.agent_token(agent_id) or self.runtime.issue_agent_token(agent_id)
        config_path = self.home / "agents" / f"{agent_name}.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps({"agent_id": agent_id, "agent_name": agent_name, "kind": profile.kind,
                                           "token": token, "hub_url": self.hub_url}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        config_path.chmod(0o600)
        self.runtime.audit("agent.connected", {"agent_id": agent_id, "kind": profile.kind})
        return {"profile": profile, "agent_id": agent_id, "token": token, "config_path": str(config_path)}

    def disable_agent(self, agent_id: str) -> None:
        with self.repository.transaction():
            profile = self.repository.get_agent(agent_id)
            if profile is None:
                return
            profile.disabled = True
            self.repository.put_agent(profile)
            self.repository.commit(f"断开 {agent_id}", author=agent_id)
        self.runtime.revoke_agent_token(agent_id)
        self.runtime.audit("agent.disconnected", {"agent_id": agent_id})

    def agent(self, agent_id: str) -> AgentProfile:
        profile = self.repository.get_agent(agent_id)
        if profile is None or profile.disabled:
            raise CognitiveError(f"Unknown or disabled agent: {agent_id}")
        return profile

    def authenticate(self, token: str) -> AgentProfile:
        agent_id = self.runtime.agent_for_token(token)
        if not agent_id:
            raise PermissionError("Invalid agent token")
        return self.agent(agent_id)

    def local_agent(self) -> str:
        return self.register_agent("cli", "cli")["agent_id"]

    def set_agent_meta(self, agent_id: str, **values: Any) -> None:
        meta = self.runtime.get_config("agent_meta", {}) or {}
        meta.setdefault(agent_id, {}).update(values)
        self.runtime.set_config("agent_meta", meta)

    def _touch(self, agent_id: str, what: str) -> None:
        """Remember when each agent last recalled / captured, to spot hooks that silently stopped working."""
        activity = self.runtime.get_config("agent_activity", {}) or {}
        activity.setdefault(agent_id, {})[what] = time.time()
        self.runtime.set_config("agent_activity", activity)

    # ------------------------------------------------------------------ spaces
    @staticmethod
    def spaces_for(agent_id: str, project_space: str = "") -> list[str]:
        spaces = ["user/shared", f"agent/{agent_id}/private"]
        if project_space:
            spaces.insert(0, project_space)
        return spaces

    def _project(self, cwd: str):
        return self.projects.resolve(cwd) if cwd else None

    # ------------------------------------------------------------------ per-turn hooks
    def hook_recall(self, agent_id: str, session_id: str, prompt: str, cwd: str = "", mode: str = "inject") -> dict[str, Any]:
        settings = self.runtime.settings()
        rs = settings["recall"]
        prompt = strip_memory_context(prompt)
        if not prompt.strip():
            return {"context": "", "memory_ids": []}
        self._touch(agent_id, "recall")
        project = self._project(cwd)
        spaces = self.spaces_for(agent_id, project.space if project else "")
        key = f"{agent_id}|{session_id}"
        deep = is_deep(prompt, settings)
        seen = set() if deep else self.runtime.delivered_recently(key, rs["dedup_hours"] * 3600)
        policy = self.projects.embedding_policy(cwd)
        embed_mode = self._embedding_mode(policy)
        vector, pending = None, None
        if embed_mode == "cache":
            vector = self._cached_query(prompt)
        elif embed_mode == "network":
            cached = self.vectors.get(self.embedder.key(prompt[:4000]))
            if cached is not None:
                vector = self._vector_query(cached)
            else:
                pending = self._pool.submit(self.embedder.embed, prompt[:4000])
                try:
                    vector = self._vector_query(pending.result(timeout=float(settings["embedding"]["wait_seconds"])))
                    pending = None
                except FutureTimeout:
                    pass
                except Exception:
                    pending = None
        hits = self.recaller.search(prompt[:4000], spaces, limit=rs["max_items"], min_relevance=rs["min_relevance"],
                                    exclude=seen, vector=vector)
        if pending is not None:
            pending.add_done_callback(lambda f: self._late_vector_recall(f, agent_id, session_id, prompt, spaces))
        lines: list[str] = []
        owner: dict[str, str] = {}
        for hit in hits:
            line = memory_line(hit.memory)
            owner[line] = hit.memory.id
            lines.append(line)
            if deep:
                events = self.recaller.raw_evidence(hit.memory, spaces)
                lines.extend(evidence_block(hit.memory, events, allow_missing=False))
        for line, item_id in self._structure_lines(prompt[:4000], spaces, seen):
            owner[line] = item_id
            lines.append(line)
        raws = self.recaller.raw(prompt, spaces, limit=rs["raw_items"] + 3, unprocessed_only=not deep)
        raws = [e for e in raws if e.session_id != session_id][: (3 if deep else rs["raw_items"])]
        lines.extend(raw_line(e, 600 if deep else 160) for e in raws)
        lines = fit(lines, rs["deep_max_chars"] if deep else rs["max_chars"])
        ids = [owner[line] for line in lines if line in owner]
        context = wrap(lines)
        if mode == "prepare":
            if lines:
                self.runtime.put_pending_context(key, "\n".join(lines))
            # Cursor has not injected anything yet. hook_mid records delivery only
            # for memories that survive its final context budget.
            return {"context": "", "prepared": bool(lines), "memory_ids": ids}
        self.runtime.mark_delivered(key, ids)
        self.runtime.log_delivery(agent_id, session_id, truncate(prompt, 500), ids, "recall-v2" + ("-deep" if deep else ""))
        return {"context": context, "memory_ids": ids, "deep": deep, "project": project.name if project else ""}

    def _structure_lines(self, prompt: str, spaces: list[str], seen: set[str]) -> list[tuple[str, str]]:
        """Episodes (processes) and entity relations the question touches, as context lines with their ids."""
        out = [(episode_line(e), e.id) for e in self.recaller.episodes(prompt, spaces, exclude=seen)]
        relations = [r for r in self.recaller.relations(prompt, spaces) if r.id not in seen]
        if relations:
            names = {e.id: e.name for e in self.index.entities_in(spaces)}
            out += [(relation_line(r, names), r.id) for r in relations]
        return out

    def hook_mid(self, agent_id: str, session_id: str) -> dict[str, Any]:
        key = f"{agent_id}|{session_id}"
        texts = self.runtime.take_pending_context(key)
        lines = fit([line for text in texts for line in text.splitlines() if line.strip()],
                    self.runtime.settings()["recall"]["max_chars"])
        memory_pattern = re.compile(r"^- \[(?!尚未整理\])[^\n]*（[^\n]*）#([A-Za-z0-9_]+)\s*$")
        ids = [match.group(1) for line in lines if (match := memory_pattern.match(line))]
        self.runtime.mark_delivered(key, ids)
        if ids:
            self.runtime.log_delivery(agent_id, session_id, "", ids, "recall-v2-prepared")
        return {"context": wrap(lines), "memory_ids": ids}

    def hook_start(self, agent_id: str, session_id: str, cwd: str = "") -> dict[str, Any]:
        today = datetime.now().date().isoformat()
        notices = self.runtime.get_config("notices", {}) or {}
        lines = []

        def once(name: str, text: str) -> None:
            mark = f"{name}:{agent_id}"
            if notices.get(mark) != today:
                notices[mark] = today
                lines.append(f"- [记忆系统提示] {text}")

        if not self.gateway.configured("extract"):
            once("no_model", "还没有配置记忆抽取模型：对话原文会照常保存，但不会形成新记忆。请告诉用户运行 `mem setup` 完成配置。")
        if self.runtime.stats().get("jobs_failed"):
            once("failed_jobs", "有记忆整理任务失败，可以提醒用户运行 `mem doctor` 查看原因。")
        if (self.runtime.get_config("sync_state", {}) or {}).get("state") == "conflict":
            once("sync_conflict", "记忆仓库同步出现冲突，可以提醒用户打开管理页处理。")
        self.runtime.set_config("notices", notices)
        if cwd:
            self._project(cwd)
        return {"context": wrap(lines), "attention": lines}

    # ------------------------------------------------------------------ capture
    def _turn_event(self, agent: AgentProfile, session: str, index: int, turn: dict, project, cwd: str) -> SourceEvent:
        native = str(turn.get("native_turn_id") or index)
        assistant = turn.get("assistant_text")
        if assistant is None:
            assistant = "\n".join(turn.get("final") or turn.get("assistant") or [])
        ts = turn.get("ts") or turn.get("occurred_at")
        occurred = datetime.fromtimestamp(float(ts), tz=timezone.utc) if isinstance(ts, (int, float)) and ts > 0 else utcnow()
        return SourceEvent(
            event_id=stable_id("evt", agent.agent_id, session, native), agent_id=agent.agent_id, session_id=session,
            native_event_id=native, turn_index=int(turn.get("turn_index", index)), device_id=self.device_id,
            space=project.space if project else "user/shared", project_id=project.project_id if project else "", cwd=cwd or "",
            privacy_mode=self.projects.privacy(cwd), embedding_policy=self.projects.embedding_policy(cwd),
            occurred_at=occurred, user_text=truncate(str(turn.get("user") or turn.get("user_text") or ""), 32000),
            assistant_text=truncate(str(assistant or ""), 32000), tools=list(turn.get("tools") or [])[:40],
        )

    def capture_transcript(self, agent_id: str, transcript_path: str, session_id: str = "", cwd: str = "",
                           last_message: str = "", force_last: bool = True) -> dict[str, Any]:
        agent = self.agent(agent_id)
        parser = PARSERS.get(agent.kind)
        if parser is None or not transcript_path or not os.path.isfile(transcript_path):
            return {"accepted": 0, "reason": "no_transcript"}
        parsed = parser(transcript_path)
        state = self.runtime.transcript_state(transcript_path) or {"sent": 0}
        mtime = os.path.getmtime(transcript_path)
        if not parsed:
            # Empty and temporarily unparseable files may still be being written.
            # Record progress without a permanent skip so a later mtime can retry.
            self.runtime.set_transcript_state(transcript_path, agent_id, int(state["sent"]), mtime)
            return {"accepted": 0, "reason": "empty"}
        idle = time.time() - parsed["mtime"] >= self.runtime.settings()["capture"]["idle_complete_seconds"]
        turns, sent, ready = parsed["turns"], int(state["sent"]), []
        for i in range(sent, len(turns)):
            turn, last = turns[i], i == len(turns) - 1
            if last and last_message and not (turn["final"] or turn["assistant"]):
                turn["final"] = [last_message]
            if turn["complete"] or (last and (force_last or idle)):
                ready.append((i, turn))
            else:
                break
        if not ready:
            self.runtime.set_transcript_state(transcript_path, agent_id, sent, mtime)
            return {"accepted": 0}
        cwd = parsed.get("cwd") or cwd
        project = self._project(cwd)
        session = str(parsed.get("session") or session_id)
        events = [self._turn_event(agent, session, i, t, project, cwd) for i, t in ready]
        receipts = self.cognition.ingest_many(events, author=agent_id)
        self.runtime.set_transcript_state(transcript_path, agent_id, ready[-1][0] + 1, mtime)
        self._touch(agent_id, "capture")
        return {"accepted": sum(r.status == "accepted" for r in receipts), "project": project.name if project else ""}

    def capture_turns(self, agent_id: str, session_id: str, turns: list[dict], cwd: str = "") -> dict[str, Any]:
        agent = self.agent(agent_id)
        project = self._project(cwd)
        events = [self._turn_event(agent, session_id, i, t, project, cwd) for i, t in enumerate(turns)]
        receipts = self.cognition.ingest_many(events, author=agent_id)
        self._touch(agent_id, "capture")
        return {"items": [r.model_dump() for r in receipts]}

    def mark_existing_transcripts(self, agent_id: str, backfill_days: float = 0) -> int:
        """When an agent is first connected, old sessions are skipped unless back-fill is requested."""
        agent = self.agent(agent_id)
        parser = PARSERS.get(agent.kind)
        if parser is None:
            return 0
        meta = (self.runtime.get_config("agent_meta", {}) or {}).get(agent_id, {})
        cutoff = time.time() - backfill_days * 86400
        marked = 0
        for pattern in transcript_globs(agent.kind, self.os_home, meta.get("codex_home")):
            for path in glob.glob(pattern, recursive=True):
                if self.runtime.transcript_state(path) is not None:
                    continue
                mtime = os.path.getmtime(path)
                if backfill_days > 0 and mtime >= cutoff:
                    continue
                try:
                    parsed = parser(path)
                except Exception:
                    parsed = None
                self.runtime.set_transcript_state(path, agent_id, len(parsed["turns"]) if parsed else 0, mtime)
                marked += 1
        return marked

    def scan_transcripts(self) -> int:
        """Catch turns whose Stop hook never ran (crash, Hub down, hook timeout)."""
        scan_days = self.runtime.settings()["capture"]["scan_days"]
        meta = self.runtime.get_config("agent_meta", {}) or {}
        cutoff = time.time() - scan_days * 86400
        captured, seen_kinds = 0, set()
        for agent in self.repository.list_agents():
            if agent.disabled or agent.device_id != self.device_id or agent.kind not in PARSERS or agent.kind in seen_kinds:
                continue
            seen_kinds.add(agent.kind)
            for pattern in transcript_globs(agent.kind, self.os_home, meta.get(agent.agent_id, {}).get("codex_home")):
                for path in glob.glob(pattern, recursive=True):
                    try:
                        mtime = os.path.getmtime(path)
                    except OSError:
                        continue
                    state = self.runtime.transcript_state(path)
                    if mtime < cutoff or (state and (state["skip"] or state["mtime"] == mtime)):
                        continue
                    try:
                        captured += self.capture_transcript(agent.agent_id, path, force_last=False)["accepted"]
                    except Exception as exc:
                        self.runtime.audit("capture.scan_failed", {"path": path, "error": str(exc)[:200]})
        return captured

    def flush_spool(self) -> int:
        """Replay hook calls that were written to disk while the Hub was not running."""
        spool = self.home / "spool"
        if not spool.is_dir():
            return 0
        done = 0
        for path in sorted(spool.glob("*.json")):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
                body = item.get("body") or {}
                agent_id = item.get("agent_id") or self.runtime.agent_for_token(item.get("token", ""))
                if item.get("action") == "capture" and agent_id:
                    self.capture_transcript(agent_id, body.get("transcript_path", ""), body.get("session_id", ""),
                                            body.get("cwd", ""), body.get("last_assistant_message", ""))
                elif item.get("action") == "turns" and agent_id:
                    self.capture_turns(agent_id, body.get("session_id", ""), body.get("turns", []), body.get("cwd", ""))
                path.unlink()
                done += 1
            except (ValueError, CognitiveError):
                path.unlink(missing_ok=True)
            except Exception:
                break
        return done

    # ------------------------------------------------------------------ explicit memory API
    def remember(self, agent_id: str, content: str, cwd: str = "", scope: str = "project", session_id: str = "manual",
                 memory_type: str = "fact", space: str = "", share: bool = False) -> dict[str, Any]:
        self.agent(agent_id)
        project = self._project(cwd)
        if not space:
            space = project.space if project and scope == "project" else "user/shared"
        if space.startswith("agent/") and space != f"agent/{agent_id}/private":
            raise PermissionError(f"{agent_id} cannot write to {space}")
        privacy = self.projects.privacy(cwd)
        # Explicit memory is a deliberate user command: it is never refused. In a private folder it
        # stays local unless the caller explicitly asks to share it with the synced repository.
        sync_remote = bool(share) or (privacy == "normal" and not space.startswith("agent/"))
        if space.startswith("agent/"):
            sync_remote = False
        project_id = project.project_id if project and space == project.space else ""
        commit = self.cognition.remember(agent_id, content, space, project_id, session_id, memory_type, self.device_id,
                                         sync_remote=sync_remote,
                                         embedding_policy=self.projects.embedding_policy(cwd))
        result = commit.model_dump(mode="json")
        result.update({"shared": sync_remote, "privacy": privacy})
        return result

    def recall(self, agent_id: str, query: str, cwd: str = "", limit: int = 10, session_id: str = "") -> dict[str, Any]:
        project = self._project(cwd)
        spaces = self.spaces_for(agent_id, project.space if project else "")
        hits = self.recaller.search(query, spaces, limit=limit, min_relevance=0.05,
                                    vector=self._vector_for_text(query, self.projects.embedding_policy(cwd)))
        lines = [memory_line(h.memory) for h in hits] + [line for line, _ in self._structure_lines(query, spaces, set())]
        self.runtime.log_delivery(agent_id, session_id, truncate(query, 500), [h.memory.id for h in hits], "recall-v2-api")
        return {
            "items": [{"memory": h.memory.model_dump(mode="json"), "score": round(h.score, 4), "relevance": round(h.relevance, 4),
                       "reasons": h.reasons} for h in hits],
            "context": wrap(lines), "query": query, "project": project.name if project else "",
            "index_generation": self.index.generation,
        }

    def memory_detail(self, memory_id: str) -> dict[str, Any] | None:
        memory = self.repository.get_memory(memory_id)
        if memory is None:
            return None
        events = []
        for evidence in memory.evidence:
            if evidence.role != "memory" and (event := self.index.get_event(evidence.event_id, evidence.revision)):
                events.append({"event_id": event.event_id, "agent_id": event.agent_id, "session_id": event.session_id,
                               "occurred_at": event.occurred_at.isoformat(), "user_text": truncate(event.user_text, 2000),
                               "assistant_text": truncate(event.assistant_text, 2000)})
        return {
            "memory": memory.model_dump(mode="json"),
            "revisions": [r.model_dump(mode="json") for r in self.repository.list_revisions(memory_id)],
            "events": events,
            "dependents": self.index.dependents(memory_id),
            "entities": [e.model_dump(mode="json") for i in memory.entities if (e := self.repository.get_entity(i))],
        }

    # ------------------------------------------------------------------ activity (admin page)
    def _memory_brief(self, memory: Memory) -> dict[str, Any]:
        return {"id": memory.id, "content": memory.content, "type": memory.type, "status": memory.status.value,
                "space": memory.space, "entities": [e.name for i in memory.entities if (e := self.repository.get_entity(i))]}

    def recent_conversations(self, limit: int = 50, agent_id: str = "") -> dict[str, Any]:
        """Turns each agent uploaded, newest first, plus when each agent last captured and recalled."""
        activity = self.runtime.get_config("agent_activity", {}) or {}
        return {
            "agents": [{"agent_id": a.agent_id, "kind": a.kind, "last_capture": activity.get(a.agent_id, {}).get("capture"),
                        "last_recall": activity.get(a.agent_id, {}).get("recall")}
                       for a in self.repository.list_agents() if not a.disabled],
            "items": [{"event_id": r["event"].event_id, "agent_id": r["event"].agent_id, "session_id": r["event"].session_id,
                       "project_id": r["event"].project_id, "occurred_at": r["event"].occurred_at.isoformat(),
                       "privacy_mode": r["event"].privacy_mode, "user_text": truncate(r["event"].user_text, 300),
                       "assistant_text": truncate(r["event"].assistant_text, 300), "processed": r["processed"],
                       "deprecated": r["deprecated"]} for r in self.index.recent_events(limit, agent_id)],
        }

    def recent_extractions(self, limit: int = 30) -> list[dict[str, Any]]:
        """What each cognitive commit (extraction, explicit memory, consolidation, correction) changed."""
        return [{"id": c.id, "kind": c.kind, "actor": c.actor, "created_at": c.created_at.isoformat(), "summary": c.summary,
                 "event_refs": c.event_refs, "model_version": c.model_version,
                 "memories": [self._memory_brief(m) for i in c.memory_ids if (m := self.repository.get_memory(i))]}
                for c in self.repository.recent_commits(limit)]

    def recent_recalls(self, limit: int = 50) -> list[dict[str, Any]]:
        """What was injected into which agent's context, for which question."""
        items = []
        for row in self.runtime.recent_deliveries(limit):
            ids = json.loads(row["memory_ids"] or "[]")
            items.append({"agent_id": row["agent_id"], "session_id": row["session_id"], "query": row["query"],
                          "strategy": row["strategy_version"], "created_at": row["created_at"],
                          "memories": [self._memory_brief(m) for i in ids if (m := self.repository.get_memory(i))]})
        return items

    def event_detail(self, event_id: str) -> dict[str, Any] | None:
        event = self.index.get_event(event_id)
        if event is None:
            return None
        return {"event": event.model_dump(mode="json"),
                "memories": [self._memory_brief(m) for m in self.index.memories_citing_event(event_id)]}

    def list_memories(self, query: str = "", space: str = "", include_inactive: bool = True) -> list[Memory]:
        memories = self.repository.list_memories()
        if not include_inactive:
            memories = [m for m in memories if m.status in RECALLABLE]
        if space:
            memories = [m for m in memories if m.space == space]
        if query:
            wanted, folded = set(terms(query)), query.casefold()
            memories = [m for m in memories if folded in m.searchable_text().casefold()
                        or relevance(wanted, set(terms(m.searchable_text()))) > 0]
        return sorted(memories, key=lambda m: m.updated_at, reverse=True)

    def correct(self, memory_id: str, content: str, actor: str = "", base_revision: int | None = None):
        return self.cognition.revise(memory_id, actor or f"user@{self.device_name}", "用户纠正", content=content, base_revision=base_revision)

    def deprecate(self, memory_id: str, actor: str = "", reason: str = "用户弃用"):
        return self.cognition.deprecate(memory_id, actor or f"user@{self.device_name}", reason)

    def deprecate_event(self, event_id: str, actor: str = "", reason: str = "用户弃用这段对话"):
        return self.cognition.deprecate_event(event_id, actor or f"user@{self.device_name}", reason)

    def undo(self, memory_id: str, actor: str = ""):
        return self.cognition.undo(memory_id, actor or f"user@{self.device_name}")

    async def process_pending(self, limit: int = 20) -> int:
        return await self.cognition.process_jobs(limit)

    async def consolidate(self) -> dict[str, Any]:
        return await self.cognition.consolidate()

    # ------------------------------------------------------------------ sync / index
    def rebuild(self, vectors_only: bool = False) -> str:
        """Rebuild the working store from Git; vectors refill from the embedding cache in the background."""
        if vectors_only:
            if self.index.graph:
                self.index.clear_vectors()
            generation = self.index.generation
        else:
            generation = self.index.rebuild(self.repository)
        self.runtime.audit("index.rebuilt", {"generation": generation, "vectors_only": vectors_only})
        return generation

    def reload_store(self) -> dict[str, Any]:
        """Switch to Neo4j (or back to the fallback) without restarting, then catch up from Git."""
        old, self.index = self.index, self._open_index()
        self.recaller.index = self.cognition.index = self.index
        old.close()
        self._catch_up()
        return self.db_status()

    def set_remote(self, url: str) -> dict[str, Any]:
        url = url.strip()
        if not url:
            raise ValueError("仓库地址不能为空")
        self.repository.set_remote(url)
        self.runtime.audit("repository.remote", {"remote": public_remote(url)})
        return {**self.repository.check_remote(), "remote": public_remote(url)}

    def memory_graph(self, include_inactive: bool = False, limit: int = 600, event_limit: int = 600) -> dict[str, Any]:
        """The layered memory graph for the 3D view: agent → raw turn → memory (+ entities) → consolidated insight."""
        memories = sorted(self.repository.list_memories(), key=lambda m: m.updated_at, reverse=True)
        if not include_inactive:
            memories = [m for m in memories if m.status in RECALLABLE]
        memories = memories[:limit]
        kept = {m.id for m in memories}
        nodes = [{"id": m.id, "kind": "core" if m.layer == "core" else "memory", "type": m.type, "label": m.content,
                  "status": m.status.value, "space": m.space, "agent": m.source_agent, "t": m.created_at.isoformat(),
                  "level": max(m.level, 1) if m.layer == "core" else 0}
                 for m in memories]
        links: list[dict[str, str]] = []
        entity_ids: set[str] = set()
        events: dict[str, int] = {}
        for m in memories:
            for entity_id in m.entities:
                entity_ids.add(entity_id)
                links.append({"source": m.id, "target": entity_id, "type": "about"})
            for source in m.derived_from:
                if source in kept or source.startswith("ep_"):
                    links.append({"source": source, "target": m.id, "type": "derived_from"})
            for relation in m.relations:
                if relation.target_id in kept and relation.type in ("supersedes", "contradicts", "refines"):
                    links.append({"source": m.id, "target": relation.target_id, "type": relation.type})
            for evidence in m.evidence:
                if evidence.role != "memory" and (evidence.event_id in events or len(events) < event_limit):
                    events.setdefault(evidence.event_id, evidence.revision)
                    links.append({"source": evidence.event_id, "target": m.id, "type": "extracted"})
        episodes = sorted((e for e in self.repository.list_episodes() if include_inactive or e.status != "deprecated"),
                          key=lambda e: e.started_at)[-300:]
        for episode in episodes:
            nodes.append({"id": episode.id, "kind": "episode", "type": episode.status, "label": episode.title, "status": episode.status,
                          "goal": episode.goal, "outcome": episode.outcome, "space": episode.space, "agent": episode.source_agent,
                          "t": episode.started_at.isoformat(), "t_end": episode.updated_at.isoformat(),
                          "steps": [{"order": s.order, "kind": s.kind, "text": s.text, "at": s.at.isoformat(), "agent": s.agent_id}
                                    for s in episode.steps]})
            for step in episode.steps:
                events.setdefault(step.event_id, step.revision)
                links.append({"source": episode.id, "target": step.event_id, "type": "includes", "label": f"{step.order}"})
            links += [{"source": episode.id, "target": m, "type": "learned"} for m in episode.memory_ids]
            links += [{"source": episode.id, "target": e, "type": "about"} for e in episode.entities]
            entity_ids.update(episode.entities)
            if episode.follows:
                links.append({"source": episode.follows, "target": episode.id, "type": "precedes"})
        relations = [r for r in self.repository.list_relations() if include_inactive or r.status != "deprecated"]
        for relation in relations:
            entity_ids.update([relation.subject, relation.object])
            links.append({"source": relation.subject, "target": relation.object, "type": "relates", "label": relation.predicate,
                          "status": relation.status, "valid_from": relation.valid_from, "valid_to": relation.valid_to})
        agents: set[str] = set()
        turns = []
        for event_id, revision in events.items():
            if event := self.index.get_event(event_id, revision):
                agents.add(event.agent_id)
                turns.append(event)
                nodes.append({"id": event_id, "kind": "event", "type": "turn", "agent": event.agent_id,
                              "session": event.session_id, "turn": event.turn_index,
                              "label": truncate(event.user_text or event.assistant_text, 200), "t": event.occurred_at.isoformat()})
                links.append({"source": event.agent_id, "target": event_id, "type": "captured"})
        # Consecutive turns of one session: the conversation's own timeline.
        turns.sort(key=lambda e: (e.agent_id, e.session_id, e.turn_index))
        for a, b in zip(turns, turns[1:]):
            if (a.agent_id, a.session_id) == (b.agent_id, b.session_id):
                links.append({"source": a.event_id, "target": b.event_id, "type": "next"})
        for agent_id in agents:
            profile = self.repository.get_agent(agent_id)
            nodes.append({"id": agent_id, "kind": "agent", "type": profile.kind if profile else "generic", "label": agent_id})
        for entity_id in entity_ids:
            if entity := self.repository.get_entity(entity_id):
                nodes.append({"id": entity.id, "kind": "entity", "type": entity.type, "label": entity.name,
                              "aliases": entity.aliases, "space": entity.space, "t": entity.created_at.isoformat()})
        present = {n["id"] for n in nodes}
        return {"nodes": nodes, "links": [l for l in links if l["source"] in present and l["target"] in present]}

    def db_status(self) -> dict[str, Any]:
        """Neo4j state and how far each store has caught up with Git."""
        head = self.repository.head()
        return {
            **self.neo4j.status(),
            "store": "neo4j" if self.index.graph else "embedded-fallback",
            "git_head": head,
            "graph_watermark": self.index.watermark,
            "in_sync": self.index.watermark == head,
            "vectors": self.index.vector_count() if self.index.graph else self.vectors.count(),
            "entities": len(self.index.entities_in(self._all_spaces())),
        }

    def _all_spaces(self) -> list[str]:
        spaces = {"user/shared", *(p.space for p in self.repository.list_projects())}
        spaces |= {f"agent/{a.agent_id}/private" for a in self.repository.list_agents()}
        return sorted(spaces)

    def _record_sync(self, result: dict[str, Any], action: str) -> dict[str, Any]:
        state = dict(result)
        state[f"last_{action}_at"] = iso_now()
        merged = {**(self.runtime.get_config("sync_state", {}) or {}), **state}
        self.runtime.set_config("sync_state", merged)
        return merged

    def pull(self) -> dict[str, Any]:
        try:
            result = self.repository.pull()
        except SyncConflict as exc:
            return self._record_sync({"state": "conflict", "last_error": str(exc)[:500]}, "pull")
        if result.get("changed"):
            self._catch_up()
        self.runtime.set_config("last_pull_ts", time.time())
        return self._record_sync(result, "pull")

    def push(self) -> dict[str, Any]:
        try:
            result = self.repository.push()
        except SyncConflict as exc:
            return self._record_sync({"state": "conflict", "last_error": str(exc)[:500]}, "push")
        return self._record_sync(result, "push")

    def sync(self) -> dict[str, Any]:
        pulled = self.pull()
        if pulled.get("state") in ("offline", "conflict"):
            return pulled
        return self.push()

    async def maintenance(self) -> dict[str, Any]:
        """Called about once a minute by the background worker."""
        result: dict[str, Any] = {"spooled": self.flush_spool(), "scanned": self.scan_transcripts()}
        settings = self.runtime.settings()
        if self.repository.remote_url():
            last_pull = float(self.runtime.get_config("last_pull_ts", 0) or 0)
            if time.time() - last_pull >= settings["sync"]["pull_hours"] * 3600:
                result["pull"] = self.pull()
        now = datetime.now()
        today = now.date().isoformat()
        if now.hour >= settings["consolidate"]["hour"] and self.runtime.get_config("last_daily", "") != today:
            result["pruned"] = self.runtime.prune()
            try:
                result["consolidate"] = await self.consolidate()
                if result["consolidate"].get("status") == "ok":
                    self.runtime.set_config("last_daily", today)
            except Exception as exc:
                result["consolidate"] = {"status": "error", "error": str(exc)[:300]}
                self.runtime.audit("consolidate.failed", {"error": str(exc)[:300]})
            if settings["sync"]["push_daily"] and self.repository.remote_url():
                result["push"] = self.push()
        return result

    # ------------------------------------------------------------------ models
    def configure_model_provider(self, provider: dict[str, Any], api_key: str = "", purposes: dict[str, dict[str, str]] | None = None) -> dict[str, Any]:
        providers = self.runtime.get_config("model_providers", []) or []
        provider = {k: v for k, v in dict(provider).items() if k not in ("api_key", "has_key", "needs_key")}
        provider.setdefault("id", stable_id("provider", provider.get("base_url", ""), provider.get("model", ""), length=12))
        previous = next((p for p in providers if p["id"] == provider["id"]), {})
        if api_key:
            provider["secret_ref"] = f"model:{provider['id']}"
            self.runtime.set_secret(provider["secret_ref"], api_key)
        elif previous.get("secret_ref") and not provider.get("secret_ref"):
            provider["secret_ref"] = previous["secret_ref"]
        from .model_gateway import ProviderConfig

        ProviderConfig.model_validate(provider)
        self.runtime.set_config("model_providers", [p for p in providers if p["id"] != provider["id"]] + [provider])
        if purposes:
            current = self.runtime.get_config("model_purposes", {}) or {}
            current.update({k: v for k, v in purposes.items() if v and v.get("provider_id")})
            self.runtime.set_config("model_purposes", current)
        self.runtime.audit("model.configured", {"provider_id": provider["id"], "api_type": provider.get("api_type", "openai")})
        return self.model_status()

    def use_preset(self, preset: str, api_key: str = "", model: str = "", base_url: str = "") -> dict[str, Any]:
        if preset not in PRESETS:
            raise ValueError(f"未知的模型预设：{preset}，可选：{', '.join(PRESETS)}")
        spec = PRESETS[preset]
        existing = next((p for p in self.runtime.get_config("model_providers", []) or [] if p["id"] == preset), {})
        if spec["needs_key"] and not api_key and not existing.get("secret_ref"):
            raise ValueError(f"{spec['name']} 需要 API Key")
        provider = {"id": preset, "name": spec["name"], "api_type": spec["api_type"], "base_url": base_url or spec.get("base_url", ""),
                    "model": model or spec.get("model", ""), "command": list(spec.get("command", []))}
        purposes = {"extract": {"provider_id": preset, "model": ""}, "consolidate": {"provider_id": preset, "model": ""}}
        if spec.get("embedding_model"):
            purposes["embedding"] = {"provider_id": preset, "model": spec["embedding_model"]}
        return self.configure_model_provider(provider, api_key, purposes)

    def use_embedding(self, provider_id: str, model: str) -> dict[str, Any]:
        """Point vector recall at a model of an already configured provider."""
        if not any(p["id"] == provider_id for p in self.runtime.get_config("model_providers", []) or []):
            raise ValueError(f"未找到模型提供方 {provider_id}，先用 mem model use / set 配置它")
        purposes = self.runtime.get_config("model_purposes", {}) or {}
        purposes["embedding"] = {"provider_id": provider_id, "model": model}
        self.runtime.set_config("model_purposes", purposes)
        return self.model_status()

    def test_embedding(self) -> dict[str, Any]:
        started = time.perf_counter()
        vector = self.embedder.embed(f"connection test {time.time()}")
        return {"ok": True, "model": self.embedder.model_id(), "dimensions": len(vector),
                "seconds": round(time.perf_counter() - started, 2)}

    def model_status(self) -> dict[str, Any]:
        providers = [dict(p) for p in self.runtime.get_config("model_providers", []) or []]
        for provider in providers:
            provider["has_key"] = bool(provider.get("secret_ref") and self.runtime.get_secret(provider["secret_ref"]))
            provider.pop("api_key", None)
        return {
            "mode": "ready" if self.gateway.configured("extract") else "needs_model",
            "providers": providers,
            "purposes": self.runtime.get_config("model_purposes", {}) or {},
            "budget": self.runtime.get_config("model_budget", {}) or {},
            "presets": {k: {"name": v["name"], "api_type": v["api_type"], "needs_key": v["needs_key"], "model": v.get("model", ""),
                            "embedding_model": v.get("embedding_model", "")} for k, v in PRESETS.items()},
        }

    # ------------------------------------------------------------------ status
    def status(self) -> dict[str, Any]:
        counts = self.index.status_counts()
        sync = self.repository.local_sync_status()
        cached = self.runtime.get_config("sync_state", {}) or {}
        if sync["state"] != "not_configured" and cached.get("state") in ("offline", "conflict"):
            sync["state"] = cached["state"]
            sync["last_error"] = cached.get("last_error", "")
        for key in ("last_pull_at", "last_push_at"):
            sync[key] = cached.get(key, "")
        model = self.model_status()
        return {
            "ready": "ready" if model["mode"] == "ready" else "needs_model",
            "device_id": self.device_id,
            "device_name": self.device_name,
            "repository": str(self.repository.root),
            "repository_head": self.repository.head(),
            "memories": sum(v for k, v in counts.items() if not k.startswith("_")),
            "active_memories": counts.get(MemoryStatus.active.value, 0),
            "review_memories": counts.get(MemoryStatus.review.value, 0),
            "unprocessed_turns": counts.get("_unprocessed_turns", 0),
            "agents": len(self.repository.list_agents()),
            "projects": len(self.repository.list_projects()),
            "index_generation": self.index.generation,
            "last_consolidated_at": self.runtime.get_config("last_consolidated_at", ""),
            "embedding": {"configured": self.embedder.configured(), "vectors": self.vectors.count(),
                          "model": self.embedder.model_id() if self.embedder.configured() else ""},
            "database": self.db_status(),
            "sync": sync,
            "runtime": self.runtime.stats(),
            "model": model,
        }

    def backup(self, destination: str | Path) -> dict[str, Any]:
        from .lifecycle import create_backup

        return create_backup(self.repository, destination, self.runtime)

    def diagnostics(self, cwd: str = "") -> dict[str, Any]:
        from .lifecycle import diagnose

        result = diagnose(self.repository, self.runtime)
        checks = result["checks"]
        checks.extend(self._embedding_policy_checks(cwd))
        if not self.gateway.configured("extract"):
            checks.append({"name": "model", "status": "warning", "message": "还没有配置记忆抽取模型，对话只会保存原文。",
                           "action": "运行 mem setup 或 mem model use <预设>。", "details": {}})
        if not self.index.graph:
            checks.append({"name": "neo4j", "status": "error" if self.neo4j.configured() else "warning",
                           "message": "Neo4j 没有运行，召回只用临时的本地索引，图关联和向量检索不可用。",
                           "action": "运行 mem db install（已安装则 mem db start），然后 mem stop && mem start。",
                           "details": self.neo4j.status()})
        elif self.index.watermark != self.repository.head():
            checks.append({"name": "neo4j", "status": "warning", "message": "Neo4j 落后于 Git 记忆仓库。",
                           "action": "运行 mem rebuild；Hub 重启时也会自动补齐。", "details": self.db_status()})
        activity = self.runtime.get_config("agent_activity", {}) or {}
        now = time.time()
        for agent in self.repository.list_agents():
            if agent.device_id != self.device_id or agent.kind in ("cli", "generic"):
                continue
            seen = activity.get(agent.agent_id, {})
            recall, capture = seen.get("recall", 0), seen.get("capture", 0)
            if not recall and not capture:
                checks.append({"name": f"agent:{agent.agent_id}", "status": "warning",
                               "message": f"{agent.agent_id} 接入后还没有任何召回或捕获。",
                               "action": "确认已重启该 Agent；Codex 需要在会话里执行 /hooks 信任钩子。", "details": {}})
            elif now - recall < 3 * 86400 and recall - capture > 86400:
                checks.append({"name": f"agent:{agent.agent_id}", "status": "warning",
                               "message": f"{agent.agent_id} 最近在召回记忆，但超过一天没有捕获到对话，捕获钩子可能失效。",
                               "action": "查看 ~/.agent-memory/logs/hook.log；必要时重新运行 mem connect。", "details": {}})
        if any(c["status"] == "error" for c in checks):
            result["status"] = "error"
        elif any(c["status"] == "warning" for c in checks):
            result["status"] = "warning"
        return result

    def _embedding_policy_checks(self, cwd: str) -> list[dict[str, Any]]:
        """Tell the user when a local-only folder silently lost semantic recall."""
        try:
            if not self.embedder.configured() or self.embedder.is_local():
                return []
        except Exception:
            return []
        folders: list[str] = [cwd] if cwd else []
        for project in self.repository.list_projects():
            folders.extend(project.aliases.get(self.device_id, []))
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for folder in folders:
            try:
                path = Path(folder).expanduser().resolve()
            except OSError:
                continue
            if not path.is_dir() or str(path) in seen:
                continue
            seen.add(str(path))
            policy = self.projects.embedding_policy(str(path))
            if policy != "local":
                continue
            out.append({
                "name": f"embedding:{path}", "status": "warning",
                "message": f"{path} 的向量策略是 local，但当前 embedding 是远程服务：该目录的语义召回已降级为全文、实体和时间/经历匹配。",
                "action": '需要完整语义召回时，在该目录的 .agent-memory.json 写 "embedding": "remote" 显式放行；否则可配置本机 embedding（如 Ollama）。',
                "details": {"folder": str(path), "privacy": self.projects.privacy(str(path)), "embedding": policy},
            })
        return out

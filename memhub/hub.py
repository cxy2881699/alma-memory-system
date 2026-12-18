"""Memory Hub: one per device, shared by every connected agent."""
from __future__ import annotations

import asyncio
import glob
import hashlib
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

from .attach import (NO_CONTEXT_TYPES, RAW_CHARS, AttachPolicy, episode_attachment, history_line, raw_attachment,
                     superseded_line)
from . import tools as tool_records
from .cognitive import Cognition, CognitiveError
from .defaults import HUB_URL
from .embeddings import Embedder, EmbeddingStore
from .graph import GraphIndex
from .index import LocalIndex
from .model_gateway import PRESETS, PURPOSES, REASONING_EFFORTS, ModelGateway
from .neo4jd import Neo4jRuntime
from .models import (NOT_RECALLED_CLAIMS, RECALLABLE, AgentProfile, EventReceipt, Memory, MemoryStatus, SourceEvent, iso_now, stable_id,
                     utcnow)
from .projects import ProjectRegistry
from .query_rewrite import is_clarification, needs_session_context, rewrite_queries, should_rewrite
from .drafts import DraftStore
from .entities import link, normalize
from .recall import (CORRECTION_VERBS, Gate, Hit, Recaller, TopicFocus, VectorQuery, compensation_line, correction_line,
                     draft_line, episode_line, evidence_block, fit, fit_blocks, is_deep, memory_line, raw_line,
                     relation_line, rewrite_weights, rrf_merge, wrap)
from .understood_routes import NARROW_CATEGORY_MEMORIES, mentioned
from .repository import GitMemoryRepository, SyncConflict, public_remote
from .runtime import RuntimeStore
from .text import is_historical, relevance, strip_memory_context, terms, truncate
from .transcripts import PARSERS, transcript_globs

# A prompt with this many topic-specific words of its own does not lean on the session's earlier turns.
CONTEXT_OWN_TOPIC_KEYS = 3
AGENT_KINDS = ("claude", "codex", "cursor", "openclaw", "dsh", "cli", "generic")


def _restates(original: str, content: str) -> bool:
    """The memory says what the user said, near enough that quoting it again adds nothing."""
    said, kept = set(terms(original)), set(terms(content))
    return bool(said) and len(said & kept) / len(said) >= 0.8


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
        # Rewritten-query embeddings; kept apart so they never delay the main query vector.
        self._rewrite_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="memhub-rewrite")
        # Late rewrite results wait on embeddings in _rewrite_pool, so they must not occupy its workers.
        self._late_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="memhub-rewrite-late")
        # The server's event loop, set by the app. The model gateway's async client lives on it; without it
        # (CLI, direct calls in tests) query rewriting is skipped.
        self.loop: asyncio.AbstractEventLoop | None = None
        self.cognition.vector_for_text = self._vector_for_text
        self.cognition.vector_for_memory = self._vector_for_memory
        # Not in index.db: the index is rebuilt from Git, and drafts are not in Git.
        self.drafts = DraftStore(self.home / "drafts.db")
        self.cognition.drafts = self.drafts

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
        return VectorQuery(vector, self.embedder.memory_lookup(), float(es["min_similarity"]), float(es["full_similarity"]),
                           scene_lookup=lambda memory: self.embedder.cached(memory.applies_when))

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

        def scene_missing(memory: Memory) -> bool:
            return bool(memory.applies_when) and self.embedder.cached(memory.applies_when) is None

        def backfill_drafts(current_calls: int) -> int:
            if current_calls >= limit or not self.cognition.drafting():
                return current_calls
            for draft in self.drafts.pending(kind="memory"):
                if current_calls >= limit:
                    break
                dm = draft.memory
                if dm is None or not allowed(dm):
                    continue
                try:
                    if lookup(dm) is None:
                        self.embedder.embed_memory(dm)
                        current_calls += 1
                except Exception as exc:
                    self.runtime.audit("embedding.failed", {"stage": "drafts", "error": f"{type(exc).__name__}: {exc}"[:200]})
                    break
            return current_calls

        if not self.index.graph:
            for memory in self.index.recallable_memories(None, statuses):
                if calls >= limit:
                    break
                if not allowed(memory):
                    continue
                try:
                    if lookup(memory) is None:
                        self.embedder.embed_memory(memory)
                        calls += 1
                    if calls < limit and scene_missing(memory):
                        self.embedder.embed(memory.applies_when)
                        calls += 1
                except Exception as exc:
                    self.runtime.audit("embedding.failed", {"error": f"{type(exc).__name__}: {exc}"[:200]})
                    break
            return backfill_drafts(calls)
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
                if stored is not None and calls < limit and scene_missing(memory):
                    # The scene is embedded on its own; a changed scene resets the node's vector to come back here.
                    try:
                        self.embedder.embed(memory.applies_when)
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
        return backfill_drafts(calls)

    def _recall_vector(self, text: str, embed_mode: str, wait: float,
                       context: dict[str, str]) -> tuple[VectorQuery | None, Any]:
        """(vector, pending): pending is the embedding still running after `wait` seconds, or None."""
        if embed_mode == "cache":
            return self._cached_query(text), None
        if embed_mode != "network":
            return None, None
        cached = self.vectors.get(self.embedder.key(text[:4000]))
        if cached is not None:
            return self._vector_query(cached), None
        pending = self._pool.submit(self.embedder.embed, text[:4000])
        try:
            return self._vector_query(pending.result(timeout=wait)), None
        except FutureTimeout:
            self.runtime.audit("recall.vector_timeout", {**context, "prompt_len": len(text), "timeout_s": wait})
            return None, pending
        except Exception as exc:
            self.runtime.audit("embedding.failed", {**context, "error": f"{type(exc).__name__}: {exc}"[:200]})
            return None, None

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
                                                exclude=seen, vector=self._vector_query(vector), gate=self._gate(rs))
                if h.reasons and h.reasons[0] == "vector"]
        if hits:
            lines = fit([memory_line(h.memory) for h in hits], rs["max_chars"])
            if lines:
                self.runtime.put_pending_context(key, "\n".join(lines))

    # ------------------------------------------------------------------ session context
    def _session_context_query(self, agent_id: str, session_id: str, spaces: list[str], rs: dict[str, Any]) -> str:
        """Words from the session's latest captured turns, the user's and the assistant's, oldest first.

        "上次那个报错" usually points at something said a turn or two ago, most often in the assistant's reply."""
        turns = int(rs["context_turns"])
        if turns <= 0:
            return ""
        events = self.index.recent_session_events(agent_id, session_id, spaces, turns)
        limit = int(rs["context_chars_per_turn"])
        parts = [f"{truncate(e.user_text, limit)} {truncate(e.assistant_text, limit)}" for e in reversed(events)]
        return strip_memory_context(" ".join(parts)).strip()

    def _with_session_context(self, prompt: str, agent_id: str, session_id: str, spaces: list[str], seen: set[str],
                              hits: list[Hit], rs: dict[str, Any], *, keys=None,
                              focus: TopicFocus | None = None) -> tuple[list[Hit], bool]:
        """For look-backs, option picks ("选B") and conversational follow-ups, search with recent turns too.

        Context words vouch for the session's topic, not for this question, so what they find never
        displaces what the question itself matched. No model is called."""
        gate = self._gate(rs)
        own = keys if keys is not None else self.recaller.query_keys(prompt, gate, spaces)
        rare_count = len(own.rare) if own is not None else 0
        if not needs_session_context(prompt, rare_count, CONTEXT_OWN_TOPIC_KEYS):
            return hits, False
        query = self._session_context_query(agent_id, session_id, spaces, rs)
        if not query:
            return hits, False
        extra = self.recaller.search(f"{prompt} {query}"[:4000], spaces, limit=rs["max_items"],
                                     min_relevance=rs["min_relevance"], exclude=seen, gate=gate, focus=focus)
        if own is not None and rare_count >= CONTEXT_OWN_TOPIC_KEYS:
            # The prompt names its own subject and only mentions "之前" in passing: the previous turns'
            # topics are not what it asks about, so context may only add what the prompt itself matches.
            extra = [h for h in extra if own.matches(set(terms(h.memory.searchable_text())), gate.min_coverage)]
        found = {h.memory.id for h in hits}
        added = [Hit(h.memory, h.relevance, h.score, [*h.reasons, "context"], h.signals)
                 for h in extra if h.memory.id not in found][:max(0, int(rs["max_items"]) - len(hits))]
        return (hits + added, True) if added else (hits, False)

    # ------------------------------------------------------------------ query rewriting
    def _rewrite_allowed(self, prompt: str, cwd: str, rs: dict[str, Any]) -> bool:
        """Rewrite only when it is configured, the rule gate matches, and no private text would leave the device."""
        if not rs["rewrite_enabled"] or self.loop is None or not self.gateway.configured("rewrite_expand"):
            return False
        if not should_rewrite(prompt):
            return False
        if self.projects.privacy(cwd) != "normal" and not self._rewrite_models_local():
            self.runtime.audit("recall.rewrite_skipped", {"reason": "privacy", "cwd": cwd[:200]})
            return False
        return True

    def _rewrite_models_local(self) -> bool:
        return self.gateway.is_local("rewrite_expand") and (
            not self.gateway.configured("rewrite_classify") or self.gateway.is_local("rewrite_classify"))

    def _shareable_history(self, history: list[dict[str, str]]) -> list[str]:
        """Earlier prompts the rewrite models may see: a session can move between folders, and a
        private folder's prompts never go to a remote model."""
        if self._rewrite_models_local():
            return [row["prompt"] for row in history]
        return [row["prompt"] for row in history if self.projects.privacy(row["cwd"]) == "normal"]

    def _start_rewrite(self, prompt: str, history: list[dict[str, str]], cwd: str, rs: dict[str, Any]):
        """Start the rewrite chain on the event loop, or return None when this turn is not rewritten."""
        loop = self.loop
        if not self._rewrite_allowed(prompt, cwd, rs) or loop is None:
            return None
        # Bounded so a slow model cannot deliver its result into a later, unrelated turn.
        coroutine = asyncio.wait_for(rewrite_queries(self.gateway, self.home, prompt, self._shareable_history(history)),
                                     float(rs["rewrite_late_window_s"]))
        try:
            return asyncio.run_coroutine_threadsafe(coroutine, loop)
        except RuntimeError:
            coroutine.close()  # the loop closed while the server shuts down
            return None

    def _rewrite_failed(self, exc: BaseException, context: dict[str, str]) -> None:
        self.runtime.audit("recall.rewrite_failed", {**context, "error": f"{type(exc).__name__}: {exc}"[:200]})

    def _await_rewrite(self, future, deadline: float, context: dict[str, str]) -> list[str] | None:
        """The rewritten queries, [] when the models failed or declined, None when not finished by the deadline."""
        try:
            return future.result(timeout=max(0.0, deadline - time.monotonic()))
        except FutureTimeout:
            if not future.done():
                return None
        except Exception as exc:
            self._rewrite_failed(exc, context)
            return []
        # Finished right at the deadline, or the chain itself raised a timeout: read its real outcome.
        try:
            return future.result(timeout=0)
        except Exception as exc:
            self._rewrite_failed(exc, context)
            return []

    def _query_vectors(self, queries: list[str], embed_mode: str, deadline: float) -> list[VectorQuery | None]:
        """Vectors for rewritten queries under the same embedding policy; any not ready by the deadline is None."""
        if embed_mode == "cache":
            return [self._cached_query(q) for q in queries]
        if embed_mode != "network":
            return [None] * len(queries)
        futures = [self._rewrite_pool.submit(self.embedder.embed, q[:4000]) for q in queries]
        vectors: list[VectorQuery | None] = []
        for future in futures:
            # Not ready or failed: this query still searches by words, graph and time.
            try:
                vectors.append(self._vector_query(future.result(timeout=max(0.0, deadline - time.monotonic()))))
            except FutureTimeout:
                future.cancel()
                vectors.append(None)
            except Exception as exc:
                self.runtime.audit("embedding.failed", {"stage": "rewrite", "error": f"{type(exc).__name__}: {exc}"[:200]})
                vectors.append(None)
        return vectors

    def _rewrite_hits(self, queries: list[str], spaces: list[str], seen: set[str], embed_mode: str,
                      deadline: float) -> list[list[Hit]]:
        rs = self.runtime.settings()["recall"]
        return [self.recaller.search(q, spaces, limit=rs["max_items"], min_relevance=rs["min_relevance"],
                                     exclude=seen, vector=vector, gate=self._gate(rs))
                for q, vector in zip(queries, self._query_vectors(queries, embed_mode, deadline))]

    @staticmethod
    def _rewrite_weights(rewrites: int, rs: dict[str, Any]) -> list[float] | None:
        return rewrite_weights(rewrites, float(rs["route_weights"].get("rewrite", 0.7))) if rs["rrf_enabled"] else None

    def _late_rewrite_recall(self, future, agent_id: str, session_id: str, spaces: list[str], embed_mode: str,
                             delivered: set[str]) -> None:
        # Runs on the event loop thread: hand off, never embed or search here.
        if future.cancelled():
            return  # the server is shutting down
        try:
            self._late_pool.submit(self._late_rewrite_work, future, agent_id, session_id, spaces, embed_mode, delivered)
        except RuntimeError:
            pass  # submit after close(): the Hub is shutting down

    def _late_rewrite_work(self, future, agent_id: str, session_id: str, spaces: list[str], embed_mode: str,
                           delivered: set[str]) -> None:
        """The rewrite finished after the turn started: queue what it found for the next tool call."""
        context = {"agent_id": agent_id, "session_id": session_id}
        try:
            queries = future.result()
        except Exception as exc:
            self._rewrite_failed(exc, context)
            return
        if not queries:
            return
        try:
            rs = self.runtime.settings()["recall"]
            key = f"{agent_id}|{session_id}"
            seen = delivered | self.runtime.delivered_recently(key, rs["dedup_hours"] * 3600)
            deadline = time.monotonic() + float(rs["late_embed_timeout_s"])
            lists = self._rewrite_hits(queries, spaces, seen, embed_mode, deadline)
            hits = rrf_merge([[], *lists], limit=rs["max_items"], k=int(rs["rrf_k"]),
                             weights=self._rewrite_weights(len(lists), rs))
            lines = fit([memory_line(h.memory) for h in hits], rs["max_chars"])
            if lines:
                self.runtime.put_pending_context(key, "\n".join(lines))
            self.runtime.audit("recall.rewrite_late", {**context, "n": len(lines)})
        except Exception as exc:
            # Nobody reads this task's future; without the audit the failure would vanish.
            self._rewrite_failed(exc, {**context, "stage": "late"})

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
        self.loop = None
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._rewrite_pool.shutdown(wait=False, cancel_futures=True)
        self._late_pool.shutdown(wait=False, cancel_futures=True)
        self.embedder.close()
        self.vectors.close()
        self.drafts.close()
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

    def _topic_focus(self, agent_id: str, session_id: str, spaces: list[str], cwd: str, project,
                     gate: Gate) -> TopicFocus:
        """Subfolder path and recent-turn narrow entities/categories to disambiguate shared workspaces."""
        subpath_terms: set[str] = set()
        if cwd and project is not None:
            try:
                resolved = str(Path(cwd).expanduser().resolve())
            except OSError:
                resolved = ""
            roots = project.aliases.get(self.device_id, [])
            matched_root = max((r for r in roots if resolved.startswith(r.rstrip("/") + "/")), key=len, default="")
            if matched_root:
                rel = resolved[len(matched_root.rstrip("/")) + 1:]
                subpath_terms.update(terms(rel))
        entities: set[str] = set()
        categories: set[str] = set()
        events = self.index.recent_session_events(agent_id, session_id, spaces, 2)
        if events:
            snippet = strip_memory_context(" ".join(
                f"{truncate(e.user_text, 400)} {truncate(e.assistant_text, 400)}" for e in events
            ))
            visible = self.index.entities_in(spaces)
            linked = link(snippet, visible)
            if linked:
                entities.update(self.recaller.specific_entities(linked, gate) if gate.rarity else linked)
            counts = self.index.categories_in(spaces, [s.value for s in RECALLABLE])
            narrow = {c for c, n in counts.items() if n <= NARROW_CATEGORY_MEMORIES}
            if narrow:
                categories.update(normalize(c) for c in mentioned(snippet, narrow))
        return TopicFocus(frozenset(subpath_terms), frozenset(entities), frozenset(categories))

    def _memory_state_token(self, memory: Memory, drafting: bool) -> str:
        draft_part = ""
        if drafting:
            corr = self.drafts.corrections([memory.id]).get(memory.id, [])
            if corr:
                draft_part = corr[-1].id
        return f"{memory.status.value}:{memory.revision}:{memory.status_reason}:{draft_part}"

    def _replacement_memory(self, mem: Memory, spaces: list[str]) -> Memory | None:
        m = re.search(r"\b(mem_[A-Za-z0-9_]+)\b", mem.status_reason or "")
        if m:
            rep = self.repository.get_memory(m.group(1))
            if rep is not None and rep.space in spaces:
                return rep
        for candidate in self.repository.list_memories():
            if candidate.space not in spaces or candidate.status not in RECALLABLE:
                continue
            if any(r.type == "supersedes" and r.target_id == mem.id for r in candidate.relations):
                return candidate
        return None

    def _session_state_and_compensations(
        self, key: str, within_seconds: float, spaces: list[str], drafting: bool
    ) -> tuple[dict[str, str], list[tuple[str, str, str]], dict[str, str]]:
        """Inspect memories already delivered in this session to unlock revised ones and emit compensation notices."""
        records = self.runtime.delivered_records(key, within_seconds)
        current_states: dict[str, str] = {}
        notices: list[tuple[str, str, str]] = []  # (old_mid, line, new_mid_if_any)
        compensated_updates: dict[str, str] = {}
        for mid, info in records.items():
            if not mid.startswith("mem_"):
                continue
            mem = self.repository.get_memory(mid)
            if mem is None or mem.space not in spaces:
                continue
            corr_drafts = self.drafts.corrections([mid]).get(mid, []) if drafting else []
            latest_draft = corr_drafts[-1] if corr_drafts else None
            draft_part = latest_draft.id if latest_draft else ""
            token = f"{mem.status.value}:{mem.revision}:{mem.status_reason}:{draft_part}"
            current_states[mid] = token
            prev_comp = info["compensated_token"]
            if not prev_comp or token == prev_comp:
                continue
            if mem.status == MemoryStatus.deprecated:
                notices.append((mid, compensation_line(mid, "deprecated", mem.status_reason), ""))
                compensated_updates[mid] = token
            elif mem.status == MemoryStatus.superseded:
                rep = self._replacement_memory(mem, spaces)
                if rep is not None:
                    notices.append((mid, compensation_line(mid, "updated", rep.content, rep.id), rep.id))
                else:
                    notices.append((mid, compensation_line(mid, "deprecated", mem.status_reason or "已被新记录替代"), ""))
                compensated_updates[mid] = token
            elif latest_draft is not None and not prev_comp.endswith(f":{latest_draft.id}"):
                verb = CORRECTION_VERBS.get(latest_draft.op, "改为")
                detail = verb if (latest_draft.op == "deprecate" or latest_draft.memory is None) \
                    else f"{verb}：{latest_draft.memory.content}"
                notices.append((mid, compensation_line(mid, "draft", detail, latest_draft.id), latest_draft.id))
                compensated_updates[mid] = token
            elif f"{mem.status.value}:{mem.revision}:" != ":".join(prev_comp.split(":")[:2]) + ":":
                notices.append((mid, compensation_line(mid, "updated", mem.content, mem.id), mem.id))
                compensated_updates[mid] = token
        return current_states, notices, compensated_updates

    def commit_delivery(self, plan: dict[str, Any] | None) -> None:
        """Persist delivery state once the response is confirmed deliverable to the client."""
        if not plan:
            return
        key = plan["key"]
        ids = plan.get("ids") or []
        if ids:
            self.runtime.mark_delivered(key, ids, turn_seq=int(plan.get("turn_seq", 0)),
                                        state_tokens=plan.get("state_tokens"))
        if plan.get("compensated"):
            self.runtime.mark_compensated(key, plan["compensated"])
        if plan.get("log"):
            log_args = plan["log"]
            self.runtime.log_delivery(log_args["agent_id"], log_args["session_id"], log_args["query"],
                                      ids, log_args["strategy"])

    def rollback_delivery(self, plan: dict[str, Any] | None) -> None:
        """Undo side effects when the hook client timed out or disconnected before receiving the payload."""
        if not plan:
            return
        if plan.get("pending_row_ids"):
            self.runtime.restore_pending_context(plan["pending_row_ids"])
        self.runtime.audit("recall.client_disconnected", {
            "agent_id": plan.get("agent_id", ""),
            "session_id": plan.get("session_id", ""),
            "memory_ids": plan.get("ids") or [],
        })

    # ------------------------------------------------------------------ per-turn hooks
    def hook_recall(self, agent_id: str, session_id: str, prompt: str, cwd: str = "", mode: str = "inject", *,
                    commit_delivery: bool = True) -> dict[str, Any]:
        started = time.monotonic()
        settings = self.runtime.settings()
        rs = settings["recall"]
        prompt = strip_memory_context(prompt)
        if not prompt.strip():
            return {"context": "", "memory_ids": []}
        self._touch(agent_id, "recall")
        # Keep the turn's question: Stop hooks may only carry the final answer, and the
        # pair is what makes a complete turn without parsing any harness-specific log.
        turn_seq = self.runtime.set_session_prompt(agent_id, session_id, prompt, cwd)
        project = self._project(cwd)
        spaces = self.spaces_for(agent_id, project.space if project else "")
        key = f"{agent_id}|{session_id}"
        deep = is_deep(prompt, settings)
        clarify = is_clarification(prompt)
        drafting = self.cognition.drafting()
        within_sec = float(rs["dedup_hours"]) * 3600
        current_states, comp_notices, comp_updates = self._session_state_and_compensations(
            key, within_sec, spaces, drafting
        )
        seen = set() if (deep or clarify) else self.runtime.delivered_recently(
            key, within_sec, current_turn=turn_seq, max_turns=int(rs.get("dedup_turns", 8)),
            current_states=current_states,
        )
        policy = self.projects.embedding_policy(cwd)
        embed_mode = self._embedding_mode(policy)
        sh = settings["session_history"]
        # Read the window before writing this turn, so the history never contains the current prompt.
        history = self.runtime.get_session_prompt_history(agent_id, session_id, int(sh["rewrite_turns"]))
        self.runtime.push_session_prompt_history(agent_id, session_id, prompt, cwd,
                                                 int(sh["keep_turns"]), int(sh["prompt_max_chars"]))
        context = {"agent_id": agent_id, "session_id": session_id}
        # The rewrite chain runs on the event loop while the original prompt is embedded and searched here.
        rewrite = self._start_rewrite(prompt, history, cwd, rs)
        vector, pending = self._recall_vector(prompt, embed_mode, float(settings["embedding"]["wait_seconds"]), context)
        if self.embedder.configured() and embed_mode != "network":
            # Configured but held back by the folder's policy: worth knowing when recall feels weaker.
            self.runtime.audit("recall.vector_degraded", {"agent_id": agent_id, "mode": embed_mode, "policy": policy,
                                                           "cache_hit": vector is not None})
        gate = self._gate(rs)
        focus = self._topic_focus(agent_id, session_id, spaces, cwd, project, gate)
        keys = self.recaller.query_keys(prompt[:4000], gate, spaces)  # once per turn, shared by every route below
        hits = self.recaller.search(prompt[:4000], spaces, limit=rs["max_items"], min_relevance=rs["min_relevance"],
                                    exclude=seen, vector=vector, gate=gate, keys=keys, focus=focus)
        hits, contextual = self._with_session_context(prompt, agent_id, session_id, spaces, seen, hits, rs,
                                                      keys=keys, focus=focus)

        if pending is not None:
            pending.add_done_callback(lambda f: self._late_vector_recall(f, agent_id, session_id, prompt, spaces))
        rewritten, late_rewrite = False, None
        if rewrite is not None:
            queries = self._await_rewrite(rewrite, started + float(rs["rewrite_wait_s"]), context)
            if queries is None:
                late_rewrite = rewrite
                self.runtime.audit("recall.rewrite_deferred", context)
            elif queries:
                try:
                    deadline = started + float(rs["rewrite_embed_deadline_s"])
                    lists = self._rewrite_hits(queries, spaces, seen, embed_mode, deadline)
                    hits = rrf_merge([hits, *lists], limit=rs["max_items"], k=int(rs["rrf_k"]),
                                     weights=self._rewrite_weights(len(lists), rs))
                    rewritten = any(lists)  # gated like the prompt: a rewrite may find nothing that qualifies
                except Exception as exc:
                    # The original prompt's results are already in hand; keep them.
                    self._rewrite_failed(exc, {**context, "stage": "search"})
        if gate.dedup_cosine > 0 and (contextual or rewritten):
            # Session context and rewritten queries search separately and can bring back a repeat.
            lookup = vector or (VectorQuery(None, self.embedder.memory_lookup()) if self.embedder.configured() else None)
            hits = self.recaller.select_distinct(hits, int(rs["max_items"]), gate, lookup)
        # Emit explicit compensation notices first when earlier session memories were revised/deprecated.
        blocks: list[list[str]] = []
        owner: dict[str, str] = {}
        comp_line_to_old: dict[str, str] = {}
        replaced_ids: set[str] = set()
        for old_mid, comp_line, new_mid in comp_notices:
            blocks.append([comp_line])
            comp_line_to_old[comp_line] = old_mid
            if new_mid:
                owner[comp_line] = new_mid
                replaced_ids.add(new_mid)
        if replaced_ids:
            hits = [h for h in hits if h.memory.id not in replaced_ids]
        # Each memory travels with its evidence; then processes and relations; then raw turns.
        structure = self._structure_lines(prompt[:4000], spaces, seen, gate, keys)
        attach = AttachPolicy.from_settings(rs) if not deep else None
        shown = {item_id for _, item_id in structure} | seen
        corrections = self.drafts.corrections(h.memory.id for h in hits) if drafting else {}
        for rank, hit in enumerate(hits):
            line = memory_line(hit.memory)
            owner[line] = hit.memory.id
            pending_corr = [correction_line(d.op, d.memory) for d in corrections.get(hit.memory.id, [])[-1:]]
            if deep:
                extra = evidence_block(hit.memory, self.recaller.raw_evidence(hit.memory, spaces), allow_missing=False)
            elif attach is not None and rank < attach.items and not pending_corr:
                extra = self._attachment(hit.memory, spaces, attach, prompt, shown)
            else:
                extra = []
            blocks.append([line, *pending_corr, *extra])
        if drafting:
            # Today's drafts follow the formal memories: staged conclusions, settled by the night.
            for line, draft_id in self._draft_lines(prompt[:4000], spaces, seen | replaced_ids, gate, keys, hits, rs,
                                                    vector=vector):
                owner[line] = draft_id
                blocks.append([line])
        for line, item_id in structure:
            owner[line] = item_id
            blocks.append([line])
        raws = self.recaller.raw(prompt, spaces, limit=rs["raw_items"] + 3, unprocessed_only=not deep, gate=gate, keys=keys)
        raws = [e for e in raws if e.session_id != session_id][: (3 if deep else rs["raw_items"])]
        blocks.extend([raw_line(e, 600 if deep else 160)] for e in raws)
        lines = fit_blocks(blocks, rs["deep_max_chars"] if deep else rs["max_chars"])
        ids = list(dict.fromkeys(owner[line] for line in lines if line in owner))
        emitted_comps = {
            old_mid: comp_updates[old_mid]
            for line in lines if (old_mid := comp_line_to_old.get(line)) and old_mid in comp_updates
        }
        if gate.enabled and not lines:
            # Nothing here is related to the question; saying nothing beats misleading the Agent.
            self._audit_abstained(prompt, agent_id, session_id, spaces, keys, vector, deep, bool(seen))
        if late_rewrite is not None:
            # Registered after this turn's ids are known, so the late result never repeats them.
            late_rewrite.add_done_callback(
                lambda f: self._late_rewrite_recall(f, agent_id, session_id, spaces, embed_mode, set(ids)))
        if mode == "prepare":
            if lines:
                self.runtime.put_pending_context(key, "\n".join(lines))
            # Cursor has not injected anything yet. hook_mid records delivery only
            # for memories that survive its final context budget.
            return {"context": "", "prepared": bool(lines), "memory_ids": ids}
        state_tokens: dict[str, str] = {}
        for mid in ids:
            if mid.startswith("mem_") and (m := self.repository.get_memory(mid)) is not None:
                state_tokens[mid] = self._memory_state_token(m, drafting)
        strategy = "recall-v2" + ("-context" if contextual else "") + ("-rewrite" if rewritten else "") + ("-deep" if deep else "")
        plan = {
            "key": key, "agent_id": agent_id, "session_id": session_id, "ids": ids,
            "turn_seq": turn_seq, "state_tokens": state_tokens, "compensated": emitted_comps,
            "log": {"agent_id": agent_id, "session_id": session_id, "query": truncate(prompt, 500), "strategy": strategy},
        }
        result: dict[str, Any] = {
            "context": wrap(lines), "memory_ids": ids, "deep": deep, "project": project.name if project else "",
        }
        if commit_delivery:
            self.commit_delivery(plan)
        else:
            result["_delivery"] = plan
        return result

    def _draft_lines(self, prompt: str, spaces: list[str], seen: set[str], gate: Gate, keys, hits: list[Hit],
                     rs: dict[str, Any], vector: VectorQuery | None = None) -> list[tuple[str, str]]:
        """Pending drafts matched by rare words or cached vectors, gated with the same semantic veto as formal memories."""
        limit = int(self.runtime.settings()["drafts"]["recall_items"])
        if keys is not None and gate.enabled:
            score = lambda words: keys.coverage(words) if keys.matches(words, gate.min_coverage) else None
        elif keys is not None:
            score = lambda words: keys.coverage(words) or None
        else:
            score = None
        ranked_drafts: dict[str, tuple[Any, float, bool]] = {}
        for draft, lex_val in self.drafts.search(prompt, spaces, limit * 3, score, float(rs["min_relevance"])):
            ranked_drafts[draft.id] = (draft, lex_val, False)
        if vector is not None and vector.lookup is not None:
            vec_bar = gate.min_cosine if gate.enabled else vector.min_similarity
            for draft in self.drafts.pending(spaces, "memory"):
                dm = draft.memory
                if dm is None:
                    continue
                sim = vector.similarity(dm)
                if sim >= vec_bar:
                    vrel = vector.scale(sim)
                    prev = ranked_drafts.get(draft.id)
                    ranked_drafts[draft.id] = (draft, max(vrel, prev[1] if prev else 0.0), True)
        ordered = sorted(ranked_drafts.values(), key=lambda item: (-item[1], -item[0].created_at.timestamp(), item[0].id))
        formal = {h.memory.id for h in hits}
        out: list[tuple[str, str]] = []
        for draft, rel_val, vec_vouched in ordered:
            memory = draft.memory
            if (memory is None or draft.id in seen or memory.id in formal or memory.claim in NOT_RECALLED_CLAIMS
                    or memory.status not in RECALLABLE):
                continue
            if (gate.enabled and gate.veto_cosine > 0 and not vec_vouched
                    and rel_val < gate.unconfirmed_coverage and vector is not None and vector.lookup is not None):
                from .embeddings import dot

                stored = vector.lookup(memory)
                if stored is not None and dot(vector.vector, stored) < gate.veto_cosine:
                    continue
            formal.add(memory.id)  # a memory drafted twice today is shown once, newest wording first
            out.append((draft_line(memory, draft.id), draft.id))
            if len(out) >= limit:
                break
        return out

    def _attachment(self, memory: Memory, spaces: list[str], policy: AttachPolicy, prompt: str,
                    shown: set[str]) -> list[str]:
        """At most one line under a top memory: its earlier wording first, else the process or turn it came from.

        `shown` holds episodes and turns already in this context; each is quoted once."""
        line = superseded_line(memory, self.repository.get_memory) or \
            history_line(memory, self.repository.list_revisions(memory.id), is_historical(prompt))
        if line:
            return [line]
        if memory.type in NO_CONTEXT_TYPES:
            return []
        episode = next((e for e in self.index.episodes_in(spaces)
                        if memory.id in e.memory_ids and e.status != "deprecated"), None)
        if episode is not None:
            if episode.id in shown:
                return []  # already injected in full this turn, or delivered earlier in the session
            shown.add(episode.id)
            return [episode_attachment(episode, policy.chars)]
        events = self.recaller.raw_evidence(memory, spaces)
        first = next((events[e.event_id] for e in memory.evidence if e.event_id in events and events[e.event_id].user_text.strip()), None)
        if first is None or _restates(first.user_text, memory.content):
            return []  # an explicit "remember this" is its own original words; repeating them adds nothing
        if first.key in shown:
            return []  # two memories drawn from the same turn quote it once
        shown.add(first.key)
        return [raw_attachment(first, min(policy.chars, RAW_CHARS + 20))]

    def _audit_abstained(self, prompt: str, agent_id: str, session_id: str, spaces: list[str], keys, vector,
                         deep: bool, had_seen: bool) -> None:
        """Record why nothing was injected, with what thresholds would need to change to inject something."""
        best_coverage = best_cosine = 0.0
        if keys is not None:
            for row in self.index.memory_candidates(list(keys.weights), spaces, [s.value for s in RECALLABLE], limit=50):
                if row["memory"].claim not in NOT_RECALLED_CLAIMS:
                    best_coverage = max(best_coverage, keys.coverage(row["terms"]))
        if vector is not None and not self.index.graph:
            best_cosine = max((vector.similarity(m) for m in self.index.recallable_memories(spaces, [s.value for s in RECALLABLE])
                               if m.claim not in NOT_RECALLED_CLAIMS),
                              default=0.0)
        elif vector is not None:
            found = [(m, s) for m, s in self.index.vector_search(vector.vector, spaces, [s.value for s in RECALLABLE], 5)
                     if m.claim not in NOT_RECALLED_CLAIMS]
            best_cosine = found[0][1] if found else 0.0
        self.runtime.audit("recall.abstained", {
            "agent_id": agent_id, "session_id": session_id, "prompt_len": len(prompt), "deep": deep,
            "query_keys": len(keys.weights) if keys is not None else 0,
            "best_coverage": round(best_coverage, 3), "best_cosine": round(best_cosine, 3),
            # Already delivered earlier in the session is not the same as "nothing related".
            "after_dedup": had_seen,
        })

    @staticmethod
    def _gate(rs: dict[str, Any]) -> Gate:
        """Word scoring and injection gate for automatic recall; extraction and explicit search keep the defaults."""
        return Gate.from_settings(rs)

    def _structure_lines(self, prompt: str, spaces: list[str], seen: set[str], gate: Gate | None = None,
                         keys=None) -> list[tuple[str, str]]:
        """Episodes (processes) and entity relations the question touches, as context lines with their ids."""
        out = [(episode_line(e), e.id) for e in self.recaller.episodes(prompt, spaces, exclude=seen, gate=gate, keys=keys)]
        relations = [r for r in self.recaller.relations(prompt, spaces, keys=keys if gate and gate.enabled else None)
                     if r.id not in seen]
        if relations:
            names = {e.id: e.name for e in self.index.entities_in(spaces)}
            out += [(relation_line(r, names), r.id) for r in relations]
        return out

    def hook_mid(self, agent_id: str, session_id: str, *, commit_delivery: bool = True) -> dict[str, Any]:
        key = f"{agent_id}|{session_id}"
        rows = self.runtime.take_pending_context_rows(key)
        row_ids = [rid for rid, _ in rows]
        texts = [text for _, text in rows]
        # Late vector and late rewrite results can find the same memory; inject it once.
        unique = dict.fromkeys(line for text in texts for line in text.splitlines() if line.strip())
        lines = fit(list(unique), self.runtime.settings()["recall"]["max_chars"])
        memory_pattern = re.compile(r"#([A-Za-z0-9_]+)\s*$")
        ids = list(dict.fromkeys(
            match.group(1) for line in lines
            if not line.startswith("- [尚未整理]") and (match := memory_pattern.search(line))
        ))
        turn_seq = self.runtime.session_turn_seq(agent_id, session_id)
        drafting = self.cognition.drafting()
        state_tokens = {
            mid: self._memory_state_token(m, drafting)
            for mid in ids if mid.startswith("mem_") and (m := self.repository.get_memory(mid)) is not None
        }
        prompt_info = self.runtime.get_session_prompt(agent_id, session_id)
        query_preview = truncate(prompt_info["prompt"], 500) if prompt_info else ""
        plan = {
            "key": key, "agent_id": agent_id, "session_id": session_id, "ids": ids,
            "turn_seq": turn_seq, "state_tokens": state_tokens, "pending_row_ids": row_ids,
            "log": {"agent_id": agent_id, "session_id": session_id, "query": query_preview,
                    "strategy": "recall-v2-prepared"} if ids else None,
        }
        result: dict[str, Any] = {"context": wrap(lines), "memory_ids": ids}
        if commit_delivery:
            self.commit_delivery(plan)
        else:
            result["_delivery"] = plan
        return result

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
            # The raw turn is evidence and the basis for re-extraction later: nothing is cut here.
            occurred_at=occurred, user_text=str(turn.get("user") or turn.get("user_text") or ""),
            assistant_text=str(assistant or ""),
            tools=[t for t in (tool_records.normalize(x) for x in turn.get("tools") or []) if t is not None],
        )

    def _record_capture_health(self, agent_id: str, path: str, result: str) -> None:
        """Keep the last capture outcome per agent so a silent parser break is visible."""
        health = self.runtime.get_config("capture_health", {}) or {}
        entry = health.setdefault(agent_id, {})
        entry.update({"last_attempt": time.time(), "last_result": result, "last_path": path})
        self.runtime.set_config("capture_health", health)

    def _session_turn_texts(self, agent_id: str, session_id: str) -> set[tuple[str, str]]:
        """Already-captured turns in this session, so a text fallback and a later parser
        run cannot record the same exchange twice."""
        return {(e.user_text.strip(), e.assistant_text.strip())
                for e in self.repository.list_events()
                if e.agent_id == agent_id and e.session_id == session_id}

    def _capture_text_turn(self, agent_id: str, session_id: str, cwd: str, last_message: str,
                           native_turn_id: str = "") -> dict[str, Any] | None:
        """Pair the final assistant message with the prompt remembered at recall time.

        Some harnesses hand the Stop hook a transcript their current format parser cannot
        read. Dropping the turn entirely is the worst outcome; the hook already gave us
        half of it, so keep the exchange and let the parser backfill tool details later.
        """
        if not (last_message or "").strip():
            return None
        cached = self.runtime.get_session_prompt(agent_id, session_id) or {}
        user = strip_memory_context(str(cached.get("prompt") or "")).strip()
        if not user:
            return None
        turn_id = native_turn_id or "text-" + hashlib.sha256(
            f"{session_id}\x1f{user}\x1f{last_message}".encode("utf-8")).hexdigest()[:16]
        return self.capture_turns(agent_id, session_id, [{
            "native_turn_id": turn_id, "occurred_at": time.time(),
            "user_text": user, "assistant_text": last_message, "tools": [],
        }], cwd or str(cached.get("cwd") or ""))

    def capture_transcript(self, agent_id: str, transcript_path: str, session_id: str = "", cwd: str = "",
                           last_message: str = "", force_last: bool = True) -> dict[str, Any]:
        agent = self.agent(agent_id)
        parser = PARSERS.get(agent.kind)
        if parser is None or not transcript_path or not os.path.isfile(transcript_path):
            self._record_capture_health(agent_id, transcript_path, "no_transcript")
            return {"accepted": 0, "reason": "no_transcript"}
        parsed = parser(transcript_path)
        state = self.runtime.transcript_state(transcript_path) or {"sent": 0}
        mtime = os.path.getmtime(transcript_path)
        session_hint = session_id or Path(transcript_path).stem
        if parsed and parsed.get("skip"):
            # Intentional non-conversations (subagents, Codex external imports) are marked
            # so capture health only warns about formats we actually fail to understand.
            self.runtime.set_transcript_state(transcript_path, agent_id, 0, mtime, skip=True)
            self._record_capture_health(agent_id, transcript_path, "skipped")
            return {"accepted": 0, "reason": str(parsed["skip"])}
        if not parsed:
            # Empty and temporarily unparseable files may still be being written.
            # Record progress without a permanent skip so a later mtime can retry.
            self.runtime.set_transcript_state(transcript_path, agent_id, int(state["sent"]), mtime)
            fallback = self._capture_text_turn(agent_id, session_hint, cwd, last_message)
            if fallback is not None:
                accepted = int(fallback.get("accepted") or 0)
                self._record_capture_health(agent_id, transcript_path, "text_fallback" if accepted else "duplicate")
                return {"accepted": accepted, "reason": "text_fallback", "items": fallback.get("items", [])}
            self._record_capture_health(agent_id, transcript_path, "empty")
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
            self._record_capture_health(agent_id, transcript_path, "no_new_turns")
            return {"accepted": 0}
        cwd = parsed.get("cwd") or cwd
        project = self._project(cwd)
        session = str(parsed.get("session") or session_hint)
        events = [self._turn_event(agent, session, i, t, project, cwd) for i, t in ready]
        known = self._session_turn_texts(agent_id, session)
        fresh = [e for e in events if (e.user_text.strip(), e.assistant_text.strip()) not in known]
        receipts = self.cognition.ingest_many(fresh, author=agent_id)
        self.runtime.set_transcript_state(transcript_path, agent_id, ready[-1][0] + 1, mtime)
        self._touch(agent_id, "capture")
        self._record_capture_health(agent_id, transcript_path, "accepted" if fresh else "duplicate")
        return {"accepted": sum(r.status == "accepted" for r in receipts), "project": project.name if project else ""}

    def capture_turns(self, agent_id: str, session_id: str, turns: list[dict], cwd: str = "") -> dict[str, Any]:
        agent = self.agent(agent_id)
        project = self._project(cwd)
        events = [self._turn_event(agent, session_id, i, t, project, cwd) for i, t in enumerate(turns)]
        known = self._session_turn_texts(agent_id, session_id)
        duplicates = {e.event_id: EventReceipt(event_id=e.event_id, revision=e.revision, status="duplicate",
                                               detail="same turn already captured")
                      for e in events if (e.user_text.strip(), e.assistant_text.strip()) in known}
        fresh = [e for e in events if e.event_id not in duplicates]
        ingested = {r.event_id: r for r in self.cognition.ingest_many(fresh, author=agent_id)}
        receipts = [duplicates.get(e.event_id) or ingested.get(e.event_id) for e in events]
        receipts = [r for r in receipts if r is not None]
        self._touch(agent_id, "capture")
        self._record_capture_health(agent_id, "", "accepted" if fresh else "duplicate")
        return {"items": [r.model_dump() for r in receipts],
                "accepted": sum(r.status == "accepted" for r in receipts)}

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
                self.runtime.set_transcript_state(path, agent_id, len(parsed["turns"]) if parsed else 0, mtime,
                                                  skip=bool(parsed and parsed.get("skip")))
                marked += 1
        return marked

    def scan_transcripts(self) -> int:
        """Catch turns whose Stop hook never ran (crash, Hub down, hook timeout)."""
        scan_days = self.runtime.settings()["capture"]["scan_days"]
        meta = self.runtime.get_config("agent_meta", {}) or {}
        activity = self.runtime.get_config("agent_activity", {}) or {}
        cutoff = time.time() - scan_days * 86400
        captured, seen_kinds = 0, set()
        # Several agents can share one harness (for example codex-cli and codex). Scan the
        # kind once, but pick the agent that is actually in use, not whichever name sorts first.
        agents = sorted(
            (a for a in self.repository.list_agents()
             if not a.disabled and a.device_id == self.device_id and a.kind in PARSERS),
            key=lambda a: max(activity.get(a.agent_id, {}).get("capture", 0),
                              activity.get(a.agent_id, {}).get("recall", 0)),
            reverse=True,
        )
        for agent in agents:
            if agent.kind in seen_kinds:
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

    def recall(self, agent_id: str, query: str, cwd: str = "", limit: int = 10, session_id: str = "", *,
               gated: bool = False, explain: bool = False) -> dict[str, Any]:
        project = self._project(cwd)
        spaces = self.spaces_for(agent_id, project.space if project else "")
        rs = self.runtime.settings()["recall"]
        use_gate = bool(gated or explain)
        gate = self._gate(rs) if use_gate else Gate()
        min_rel = float(rs["min_relevance"]) if use_gate else 0.05
        focus = self._topic_focus(agent_id, session_id, spaces, cwd, project, gate) if use_gate else None
        keys = self.recaller.query_keys(query[:4000], gate, spaces) if gate.rarity else None
        vector = self._vector_for_text(query, self.projects.embedding_policy(cwd))
        diagnostics: dict[str, Any] | None = {} if explain else None
        hits = self.recaller.search(query, spaces, limit=limit, min_relevance=min_rel,
                                    vector=vector, gate=gate, keys=keys, focus=focus,
                                    diagnostics=diagnostics)
        lines = [memory_line(h.memory) for h in hits]
        if self.cognition.drafting():
            lines += [line for line, _ in self._draft_lines(query, spaces, set(), gate, keys, hits, rs, vector=vector)]
        lines += [line for line, _ in self._structure_lines(query, spaces, set(), gate if use_gate else None, keys)]
        self.runtime.log_delivery(agent_id, session_id, truncate(query, 500), [h.memory.id for h in hits],
                                  "recall-v2-api-gated" if use_gate else "recall-v2-api")
        hit_metrics = (diagnostics or {}).get("hit_metrics", {})
        items = []
        for h in hits:
            entry: dict[str, Any] = {
                "memory": h.memory.model_dump(mode="json"),
                "score": round(h.score, 4),
                "relevance": round(h.relevance, 4),
                "reasons": h.reasons,
            }
            if explain:
                entry["signals"] = h.signals
                entry.update(hit_metrics.get(h.memory.id, {}))
            items.append(entry)
        out: dict[str, Any] = {
            "items": items,
            "context": wrap(lines), "query": query, "project": project.name if project else "",
            "index_generation": self.index.generation,
        }
        if explain and diagnostics is not None:
            out["explain"] = {
                "spaces": spaces,
                "project": project.name if project else "",
                "focus": {
                    "subpath_terms": sorted(focus.subpath_terms) if focus else [],
                    "entities": sorted(focus.entities) if focus else [],
                    "categories": sorted(focus.categories) if focus else [],
                },
                "vector_available": vector is not None,
                **{k: v for k, v in diagnostics.items() if k != "hit_metrics"},
            }
        return out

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

    def capture_health(self) -> dict[str, Any]:
        """Per-agent capture outcome: a hook that returns 200 while parsing nothing must be visible."""
        states = self.runtime.transcript_states()
        last = self.runtime.get_config("capture_health", {}) or {}
        out = {}
        for a in self.repository.list_agents():
            if a.disabled:
                continue
            rows = [s for s in states if s["agent_id"] == a.agent_id]
            cutoff = time.time() - 7 * 86400
            unparsed = sum(1 for s in rows
                           if int(s["sent"]) == 0 and not int(s["skip"]) and float(s["mtime"]) >= cutoff
                           and os.path.isfile(s["path"]))
            info = last.get(a.agent_id, {})
            out[a.agent_id] = {"agent_id": a.agent_id, "kind": a.kind, "transcripts": len(rows),
                               "unparsed": unparsed, "last_attempt": info.get("last_attempt"),
                               "last_result": info.get("last_result", ""), "last_path": info.get("last_path", "")}
        return out

    def recent_conversations(self, limit: int = 50, agent_id: str = "") -> dict[str, Any]:
        """Turns each agent uploaded, newest first, plus when each agent last captured and recalled."""
        activity = self.runtime.get_config("agent_activity", {}) or {}
        health = self.capture_health()
        return {
            "agents": [{"agent_id": a.agent_id, "kind": a.kind, "last_capture": activity.get(a.agent_id, {}).get("capture"),
                        "last_recall": activity.get(a.agent_id, {}).get("recall"),
                        "transcripts": health.get(a.agent_id, {}).get("transcripts", 0),
                        "unparsed": health.get(a.agent_id, {}).get("unparsed", 0),
                        "last_capture_result": health.get(a.agent_id, {}).get("last_result", "")}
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

    def recover_drafts(self) -> dict[str, int]:
        return self.cognition.recover_drafts()

    async def consolidate(self) -> dict[str, Any]:
        return await self.cognition.consolidate()

    async def nightly_understanding(self, dry_run: bool = False) -> dict[str, Any]:
        return await self.cognition.nightly_understanding(dry_run=dry_run)

    # ------------------------------------------------------------------ sync / index
    def rebuild(self, vectors_only: bool = False) -> str:
        """Rebuild the working store from Git; vectors refill from the embedding cache in the background."""
        if vectors_only:
            if self.index.graph:
                self.index.clear_vectors()
            generation = self.index.generation
        else:
            generation = self.index.rebuild(self.repository)
            # Git only knows turns that reached a cognitive commit; the ones waiting as drafts stay handled.
            for key in self.drafts.turn_keys():
                self.index.mark_event_processed(key)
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
        """The layered memory graph for the 3D view: agent → raw turn → memory (+ entities) → consolidated insight.

        Nodes carry usage statistics so the renderer can make size mean something concrete:
        an entity grows with the number of distinct conversations that mention it, a memory
        grows with how often an Agent actually recalled it, and an episode grows with its
        number of steps. Everything is computed from all active memories, not just the slice
        the view renders, so a truncated graph does not change how important a node looks.
        """
        all_memories = [m for m in self.repository.list_memories()
                        if include_inactive or m.status in RECALLABLE]
        all_memories.sort(key=lambda m: m.updated_at, reverse=True)
        memories = all_memories[:limit]
        kept = {m.id for m in memories}

        now = time.time()
        cutoff90 = now - 90 * 86400
        episodes_all = sorted((e for e in self.repository.list_episodes()
                               if include_inactive or e.status != "deprecated"),
                              key=lambda e: e.started_at)
        episodes = episodes_all[-300:]

        # One event fetch shared by the view and the statistics.
        revisions: dict[str, int] = {}
        for m in all_memories:
            for evidence in m.evidence:
                if evidence.role != "memory":
                    revisions.setdefault(evidence.event_id, evidence.revision)
        for episode in episodes_all:
            for step in episode.steps:
                revisions.setdefault(step.event_id, step.revision)
        events_by_id: dict[str, SourceEvent] = {}
        for event_id, revision in revisions.items():
            if event := self.index.get_event(event_id, revision):
                events_by_id[event_id] = event

        entity_stats: dict[str, dict[str, Any]] = {}
        memory_entities: dict[str, set[str]] = {}
        memory_stats: dict[str, dict[str, Any]] = {}
        episode_stats: dict[str, dict[str, Any]] = {}
        session_entities: dict[str, dict[str, Any]] = {}

        def entity_stat(entity_id: str) -> dict[str, Any]:
            return entity_stats.setdefault(entity_id, {
                "sessions": set(), "sessions90": set(), "events": set(), "events90": set(),
                "memories": set(), "last": 0.0,
            })

        def note_entity_events(entity_id: str, events: list[SourceEvent]) -> None:
            stat = entity_stat(entity_id)
            for event in events:
                session_id = event.session_id or event.event_id
                at = event.occurred_at.timestamp()
                stat["events"].add(event.event_id)
                stat["sessions"].add(session_id)
                stat["last"] = max(stat["last"], at)
                if at >= cutoff90:
                    stat["events90"].add(event.event_id)
                    stat["sessions90"].add(session_id)

        def note_session(session_id: str, entities: set[str], at: float) -> None:
            if not entities:
                return
            bucket = session_entities.setdefault(session_id, {"entities": set(), "at": 0.0})
            bucket["entities"].update(entities)
            bucket["at"] = max(bucket["at"], at)

        for m in all_memories:
            events = [events_by_id[e.event_id] for e in m.evidence
                      if e.role != "memory" and e.event_id in events_by_id]
            sessions = {e.session_id or e.event_id for e in events}
            sessions90 = {e.session_id or e.event_id for e in events
                          if e.occurred_at.timestamp() >= cutoff90}
            last = max((e.occurred_at.timestamp() for e in events), default=m.updated_at.timestamp())
            memory_entities[m.id] = set(m.entities)
            memory_stats[m.id] = {"sessions": sessions, "sessions90": sessions90, "last": last}
            for entity_id in m.entities:
                entity_stat(entity_id)["memories"].add(m.id)
                note_entity_events(entity_id, events)
            for session_id in sessions:
                note_session(session_id, set(m.entities), last)

        for episode in episodes_all:
            events = [events_by_id[s.event_id] for s in episode.steps if s.event_id in events_by_id]
            sessions = {e.session_id or e.event_id for e in events}
            sessions90 = {e.session_id or e.event_id for e in events
                          if e.occurred_at.timestamp() >= cutoff90}
            last = max((e.occurred_at.timestamp() for e in events), default=episode.updated_at.timestamp())
            episode_stats[episode.id] = {"steps": len(episode.steps), "sessions": sessions,
                                         "sessions90": sessions90, "last": last}
            for entity_id in episode.entities:
                note_entity_events(entity_id, events)
            for session_id in sessions:
                note_session(session_id, set(episode.entities), last)

        # Recall usage: only automatic Agent recalls are stored in recall_events, and rows are
        # already unique per memory / session / day, so "recalled 7 times" means 7 conversations.
        memory_recalls: dict[str, dict[str, int]] = {}
        entity_recalls: dict[str, dict[str, int]] = {}
        for label, days in (("all", None), ("90d", 90), ("30d", 30)):
            rows = self.runtime.recall_rows(days)
            counts: dict[str, int] = {}
            keys: dict[str, set[tuple[str, str]]] = {}
            for row in rows:
                memory_id = row["memory_id"]
                counts[memory_id] = counts.get(memory_id, 0) + 1
                for entity_id in memory_entities.get(memory_id, ()):
                    keys.setdefault(entity_id, set()).add((row["session_id"], row["day"]))
            memory_recalls[label] = counts
            entity_recalls[label] = {entity_id: len(values) for entity_id, values in keys.items()}

        relations = [r for r in self.repository.list_relations() if include_inactive or r.status != "deprecated"]
        for relation in relations:
            entity_stat(relation.subject)
            entity_stat(relation.object)

        # Co-occurrence is counted per conversation, not per memory or edge: two entities are
        # connected when the same person asked about both in one session.
        pair_counts: dict[tuple[str, str], int] = {}
        pair_counts90: dict[tuple[str, str], int] = {}
        for bucket in session_entities.values():
            entities = sorted(bucket["entities"])[:40]
            for i in range(len(entities)):
                for j in range(i + 1, len(entities)):
                    key = (entities[i], entities[j])
                    pair_counts[key] = pair_counts.get(key, 0) + 1
                    if bucket["at"] >= cutoff90:
                        pair_counts90[key] = pair_counts90.get(key, 0) + 1
        ranked_pairs = sorted(pair_counts.items(), key=lambda item: item[1], reverse=True)[:1500]

        nodes: list[dict[str, Any]] = []
        for m in memories:
            stat = memory_stats.get(m.id, {})
            last = stat.get("last", 0.0)
            nodes.append({"id": m.id, "kind": "core" if m.layer == "core" else "memory", "type": m.type,
                          "label": m.content, "status": m.status.value, "space": m.space, "agent": m.source_agent,
                          "t": m.created_at.isoformat(), "level": max(m.level, 1) if m.layer == "core" else 0,
                          "stats": {"conversations_all": len(stat.get("sessions", ())),
                                    "conversations_90d": len(stat.get("sessions90", ())),
                                    "recalls_all": memory_recalls["all"].get(m.id, 0),
                                    "recalls_90d": memory_recalls["90d"].get(m.id, 0),
                                    "recalls_30d": memory_recalls["30d"].get(m.id, 0),
                                    "last_seen": datetime.fromtimestamp(last, timezone.utc).isoformat() if last else ""}})

        links: list[dict[str, Any]] = []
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

        for episode in episodes:
            stat = episode_stats.get(episode.id, {})
            last = stat.get("last", 0.0)
            nodes.append({"id": episode.id, "kind": "episode", "type": episode.status, "label": episode.title,
                          "status": episode.status, "goal": episode.goal, "outcome": episode.outcome,
                          "space": episode.space, "agent": episode.source_agent,
                          "t": episode.started_at.isoformat(), "t_end": episode.updated_at.isoformat(),
                          "steps": [{"order": s.order, "kind": s.kind, "text": s.text, "at": s.at.isoformat(), "agent": s.agent_id}
                                    for s in episode.steps],
                          "stats": {"steps": stat.get("steps", len(episode.steps)),
                                    "conversations_all": len(stat.get("sessions", ())),
                                    "conversations_90d": len(stat.get("sessions90", ())),
                                    "last_seen": datetime.fromtimestamp(last, timezone.utc).isoformat() if last else ""}})
            for step in episode.steps:
                events.setdefault(step.event_id, step.revision)
                links.append({"source": episode.id, "target": step.event_id, "type": "includes", "label": f"{step.order}"})
            links += [{"source": episode.id, "target": m, "type": "learned"} for m in episode.memory_ids]
            links += [{"source": episode.id, "target": e, "type": "about"} for e in episode.entities]
            entity_ids.update(episode.entities)
            if episode.follows:
                links.append({"source": episode.follows, "target": episode.id, "type": "precedes"})

        for relation in relations:
            entity_ids.update([relation.subject, relation.object])
            key = tuple(sorted((relation.subject, relation.object)))
            links.append({"source": relation.subject, "target": relation.object, "type": "relates", "label": relation.predicate,
                          "status": relation.status, "valid_from": relation.valid_from, "valid_to": relation.valid_to,
                          "weight_all": pair_counts.get(key, 0), "weight_90d": pair_counts90.get(key, 0)})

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
                stat = entity_stats.get(entity_id, {})
                last = stat.get("last", 0.0)
                nodes.append({"id": entity.id, "kind": "entity", "type": entity.type, "label": entity.name,
                              "aliases": entity.aliases, "space": entity.space, "t": entity.created_at.isoformat(),
                              "stats": {"conversations_all": len(stat.get("sessions", ())),
                                        "conversations_90d": len(stat.get("sessions90", ())),
                                        "events_all": len(stat.get("events", ())),
                                        "events_90d": len(stat.get("events90", ())),
                                        "memories": len(stat.get("memories", ())),
                                        "recalls_all": entity_recalls["all"].get(entity.id, 0),
                                        "recalls_90d": entity_recalls["90d"].get(entity.id, 0),
                                        "recalls_30d": entity_recalls["30d"].get(entity.id, 0),
                                        "last_seen": datetime.fromtimestamp(last, timezone.utc).isoformat() if last else ""}})
        present = {n["id"] for n in nodes}
        pairs = [{"a": a, "b": b, "all": count, "d90": pair_counts90.get((a, b), 0)}
                 for (a, b), count in ranked_pairs if a in present and b in present]
        return {"nodes": nodes, "links": [l for l in links if l["source"] in present and l["target"] in present],
                "pairs": pairs}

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
            for name, value in purposes.items():
                if value and value.get("provider_id"):
                    # A main-model change from the console does not drop a fallback set separately.
                    kept = (current.get(name) or {}).get("fallback")
                    current[name] = {**value, **({"fallback": kept} if kept and "fallback" not in value else {})}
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

    def route_model(self, purpose: str, provider_id: str, model: str, reasoning_effort: str = "") -> dict[str, Any]:
        """Point one purpose at a model of an already configured provider."""
        if reasoning_effort and reasoning_effort not in REASONING_EFFORTS:
            raise ValueError(f"未知思考程度 {reasoning_effort}，可选：{'、'.join(REASONING_EFFORTS)}")
        if purpose not in PURPOSES:
            raise ValueError(f"未知用途 {purpose}，可选：{'、'.join(sorted(PURPOSES))}")
        if not any(p["id"] == provider_id for p in self.runtime.get_config("model_providers", []) or []):
            raise ValueError(f"未找到模型提供方 {provider_id}，先用 mem model use / set 配置它")
        current = self.runtime.get_config("model_purposes", {}) or {}
        kept = {"fallback": current[purpose]["fallback"]} if (current.get(purpose) or {}).get("fallback") else {}
        purposes = {**current,
                    purpose: {"provider_id": provider_id, "model": model,
                              **({"reasoning_effort": reasoning_effort} if reasoning_effort else {}), **kept}}
        self.runtime.set_config("model_purposes", purposes)
        return self.model_status()

    def set_fallback(self, purpose: str, provider_id: str = "", model: str = "", reasoning_effort: str = "") -> dict[str, Any]:
        """Give a chat purpose a second provider for while the main one is down; an empty provider removes it."""
        from .model_gateway import CHAT_PURPOSES

        if purpose not in CHAT_PURPOSES:
            raise ValueError(f"兜底模型只用于对话类用途：{'、'.join(sorted(CHAT_PURPOSES))}")
        if reasoning_effort and reasoning_effort not in REASONING_EFFORTS:
            raise ValueError(f"未知思考程度 {reasoning_effort}，可选：{'、'.join(REASONING_EFFORTS)}")
        purposes = dict(self.runtime.get_config("model_purposes", {}) or {})
        if purpose not in purposes and purpose == "consolidate" and "extract" in purposes:
            purposes[purpose] = {k: v for k, v in purposes["extract"].items() if k != "fallback"}
        if purpose not in purposes:
            raise ValueError(f"{purpose} 还没有配置主模型，先配置主模型再添加兜底")
        entry = {k: v for k, v in purposes[purpose].items() if k != "fallback"}
        if provider_id:
            if not any(p["id"] == provider_id for p in self.runtime.get_config("model_providers", []) or []):
                raise ValueError(f"未找到模型提供方 {provider_id}，先添加它（填写 URL 和 Key）")
            if provider_id == entry.get("provider_id") and (model or "") == (entry.get("model") or ""):
                raise ValueError("兜底模型不能和主模型相同")
            entry["fallback"] = {"provider_id": provider_id, "model": model,
                                 **({"reasoning_effort": reasoning_effort} if reasoning_effort else {})}
        purposes[purpose] = entry
        self.runtime.set_config("model_purposes", purposes)
        self.runtime.audit("model.fallback", {"purpose": purpose, "provider_id": provider_id})
        return self.model_status()

    def use_embedding(self, provider_id: str, model: str) -> dict[str, Any]:
        """Point vector recall at a model of an already configured provider."""
        return self.route_model("embedding", provider_id, model)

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
            "drafts": {"enabled": self.cognition.drafting(), **self.drafts.counts()},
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
        for agent_id, info in self.capture_health().items():
            if not info["unparsed"]:
                continue
            checks.append({"name": f"capture:{agent_id}", "status": "warning",
                           "message": f"{agent_id} 有 {info['unparsed']} 个近期会话文件解析为 0 轮，可能是该 harness 的会话格式还没适配。",
                           "action": "查看 ~/.agent-memory/logs/hook.log；若对话页也没有记录，按新格式补充一份解析样本后重试。",
                           "details": info})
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

"""Write-time understanding: capture turns, extract and integrate memories, consolidate, deprecate.

Nothing is deleted. Changes become new revisions; deprecation follows the derivation chain
(raw turn -> memory -> consolidated memory), and every change is a Git commit whose author is
the agent@device (or memory-hub@device for consolidation) that caused it.
"""
from __future__ import annotations

import asyncio
import functools
import json
import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from .drafts import DraftStore, draft_for, CANCELLED
from .entities import entity_id_for, link, linkable, normalize
from .index import LocalIndex, processed_keys
from .model_gateway import ModelGateway, ModelGatewayBudgetError, ModelNotConfigured, load_prompt, redact_data, redact_text
from .models import (
    ENTITY_TYPES,
    EPISODE_STATUSES,
    RECALLABLE,
    STEP_KINDS,
    Claim,
    CognitiveCommit,
    Entity,
    EntityRelation,
    Episode,
    EpisodeStep,
    Epistemic,
    EventReceipt,
    Evidence,
    Memory,
    MemoryRevision,
    MemoryStatus,
    AGENT_CLAIMS,
    NOT_RECALLED_CLAIMS,
    Relation,
    SourceEvent,
    content_hash,
    iso_now,
    stable_id,
    utcnow,
)
from .recall import Recaller
from .repository import GitMemoryRepository
from .runtime import RuntimeStore
from . import known_memories, tools as tool_records
from .extraction_input import context_turns, is_continuation, shown_user_text, turn_segments, wants_earlier
from .recall import Gate
from .text import strip_memory_context, truncate
from .understanding import parse as parse_understanding

POLICY_VERSION = "extract-v5"  # 5: whole turns, several earlier turns, gated and graph-expanded known memories
# A turn's time is when its prompt arrived; the recall that answered it is logged a moment later.
JUST_SHOWN_GRACE = timedelta(seconds=30)
# One model call may propose this many memories; a turn split into segments gets this many per segment.
MAX_PROPOSALS = 12
# Below this many characters a prompt leans on the turn it answers.
SHORT_INPUT_CHARS = 30
# Category names shown to the extraction model so it reuses them instead of coining near-duplicates.
KNOWN_CATEGORIES_LIMIT = 40
MEMORY_TYPES = {"decision", "convention", "preference", "fact", "experience", "event", "todo", "insight"}
# Agent actions may only survive as a process record, never as a user preference or fact.
AGENT_ACTION_TYPES = {"event", "experience"}
# "用户…" content backed only by the Agent's own words or tool output is contamination.
USER_SUBJECT = re.compile(r"^\s*(用户|我(?!们))")
AGENT_SUBJECT = re.compile(r"^\s*(?:Agent|助手|AI|Claude|Codex|Cursor|模型)", re.IGNORECASE)


def _claim(value: Any) -> Claim:
    try:
        return Claim(str(value or "").strip().lower())
    except ValueError:
        return Claim.user_fact


def _grounds_user_claim(content: str, evidence: list[Evidence], turn: SourceEvent) -> bool:
    """A sentence about the user needs the user's own words, not a summary of what the Agent did."""
    if not USER_SUBJECT.search(content):
        return True
    if any(item.role == "user" for item in evidence):
        return True
    # The user may have restated or endorsed the Agent's words in this turn.
    return turn.user_text.strip() != "" and any(item.role == "assistant" and item.quote in turn.user_text for item in evidence)
OP_LABELS = {"add": "新增", "update": "更新", "support": "确认", "supersede": "取代", "dispute": "存疑",
             "explicit": "记住", "revise": "修订", "deprecate": "弃用", "review": "待复核", "undo": "撤销",
             "merge": "合并", "insight": "提炼", "expire": "过期", "keep": "保留", "episode": "经历", "relation": "关系"}


def _proposal_target(memory: Memory) -> str:
    """The formal memory a new statement proposes to replace or contest, if any."""
    return next((r.target_id for r in memory.relations if r.type in ("supersedes", "contradicts")), "")


class CognitiveError(RuntimeError):
    pass


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def memory_id_for(space: str, content: str) -> str:
    return stable_id("mem", space, re.sub(r"\s+", "", content.casefold()))


def _locked(method):
    """Run a read-modify-write on the repository under the cross-process write lock."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.repository.transaction():
            return method(self, *args, **kwargs)

    return wrapper


class Changes:
    """Memories touched by one cognitive commit, keyed by id, with the reason for each."""

    def __init__(self, repository: GitMemoryRepository, drafts: DraftStore | None = None):
        self.repository = repository
        # With drafts on, a memory proposed earlier today is the current state the next turn builds on.
        self.drafts = drafts
        self.items: dict[str, tuple[Memory, str]] = {}
        self.base_revisions: dict[str, int | None] = {}
        self.summary: Counter[str] = Counter()
        # New or changed entities referenced by the memories above, and episodes / entity relations.
        self.entities: dict[str, Entity] = {}
        self.episodes: dict[str, Episode] = {}
        self.relations: dict[str, EntityRelation] = {}

    def current(self, memory_id: str, fallback: Memory | None = None) -> Memory | None:
        if memory_id in self.items:
            return self.items[memory_id][0]
        found = self.repository.get_memory(memory_id)
        if found is None and self.drafts is not None:
            found = self.drafts.memory(memory_id)
        return found or fallback

    def put(self, memory: Memory, reason: str) -> None:
        if memory.id not in self.base_revisions:
            current = self.repository.get_memory(memory.id)
            self.base_revisions[memory.id] = memory.revision if current else None
        self.items[memory.id] = (memory, reason)
        self.summary[reason] += 1

    def __bool__(self) -> bool:
        return bool(self.items or self.episodes or self.relations)


class Cognition:
    def __init__(self, repository: GitMemoryRepository, index: LocalIndex, gateway: ModelGateway,
                 runtime: RuntimeStore, recaller: Recaller, home: Path, system_author: str = "memory-hub"):
        self.repository = repository
        self.index = index
        self.gateway = gateway
        self.runtime = runtime
        self.recaller = recaller
        self.home = home
        self.system_author = system_author
        # Set by the Hub when vector recall is available; both return a VectorQuery or None.
        self.vector_for_text = None
        self.vector_for_memory = None
        # Set by the Hub. With drafts on, changes wait in drafts.db for the night instead of going to Git.
        self.drafts: DraftStore | None = None

    def drafting(self) -> bool:
        return self.drafts is not None and bool(self.runtime.settings()["drafts"]["enabled"])

    # ================================================================== capture
    def ingest_many(self, events: list[SourceEvent], author: str, commit: bool = True) -> list[EventReceipt]:
        with self.repository.transaction():
            return self._ingest_many(events, author, commit)

    def _ingest_many(self, events: list[SourceEvent], author: str, commit: bool) -> list[EventReceipt]:
        receipts: list[EventReceipt] = []
        accepted: list[SourceEvent] = []
        for event in events:
            if event.privacy_mode == "incognito":
                receipts.append(EventReceipt(event_id=event.event_id, revision=event.revision, status="rejected", detail="incognito"))
                continue
            # Raw turns end up on GitHub; keys and tokens never need to be remembered.
            event.user_text = redact_text(strip_memory_context(event.user_text))
            event.assistant_text = redact_text(strip_memory_context(event.assistant_text))
            event.tools = redact_data(event.tools)
            self.repository.offload_tool_results(event, int(self.runtime.settings()["capture"]["tool_blob_bytes"]))
            if not event.user_text and not event.assistant_text:
                receipts.append(EventReceipt(event_id=event.event_id, revision=event.revision, status="rejected", detail="empty"))
                continue
            event.with_hash()
            latest = self.repository.get_event(event.event_id)
            if latest is not None:
                if latest.content_hash == event.content_hash:
                    receipts.append(EventReceipt(event_id=event.event_id, revision=latest.revision, status="duplicate"))
                    continue
                event.revision = latest.revision + 1
                event.with_hash()
            self.repository.put_event(event)
            self.index.upsert_event(event, processed=event.kind == "explicit")
            accepted.append(event)
            receipts.append(EventReceipt(event_id=event.event_id, revision=event.revision, status="accepted"))
        if accepted and commit:
            sessions = sorted({e.session_id for e in accepted})
            self.index.set_watermark(self.repository.commit(
                f"对话 {len(accepted)} 轮 · {author}", author=author,
                trailers={"Session": ", ".join(sessions)[:200], "Events": ", ".join(e.key for e in accepted)[:500]},
            ))
        for event in accepted:
            if event.kind == "conversation":
                self.runtime.enqueue("extract", {"event_id": event.event_id, "revision": event.revision})
        if accepted:
            self.runtime.audit("events.accepted", {"agent": author, "count": len(accepted)})
        return receipts

    # ================================================================== extraction
    async def process_jobs(self, limit: int = 20) -> int:
        if not self.gateway.configured("extract"):
            return 0
        processed = 0
        for _ in range(limit):
            job = self.runtime.claim("extract")
            if not job:
                break
            try:
                await self.extract(job["payload"]["event_id"], int(job["payload"]["revision"]))
                self.runtime.complete_job(job["id"])
                processed += 1
            except (ModelNotConfigured, ModelGatewayBudgetError):
                self.runtime.release_job(job["id"])
                break
            except Exception as exc:  # the job keeps its event; retry with backoff
                self.runtime.fail_job(job["id"], f"{type(exc).__name__}: {exc}"[:2000])
        return processed

    def _model_is_local(self, purpose: str = "extract") -> bool:
        try:
            route = self.gateway._route(purpose)
            if route.provider.api_type != "openai":
                return False
            parsed = urlsplit(route.provider.base_url)
            return (parsed.scheme in {"http", "https"} and not parsed.username and not parsed.password
                    and parsed.hostname in {"127.0.0.1", "localhost", "::1"})
        except (AttributeError, TypeError, ValueError):
            return False
        except Exception:
            return False

    def _deprecated_events(self) -> set[str]:
        deprecated = self.repository.deprecated_events()
        private_path = self.repository.root / "private_events" / "deprecations"
        deprecated.update(path.stem for path in private_path.glob("*.json"))
        return deprecated

    def _put_event_deprecation(self, event: SourceEvent, reason: str, actor: str) -> None:
        if event.privacy_mode != "local_only":
            self.repository.put_event_deprecation(event.event_id, reason, actor)
            return
        # The repository currently has no privacy-aware event-deprecation API.
        # Keep cognitive-side metadata below an already ignored private directory.
        path = self.repository.root / "private_events" / "deprecations" / f"{event.event_id}.json"
        self.repository._atomic_json(path, {
            "event_id": event.event_id, "reason": reason, "actor": actor, "created_at": iso_now(),
            "privacy_mode": "local_only",
        })

    async def extract(self, event_id: str, revision: int) -> CognitiveCommit | None:
        event = self.repository.get_event(event_id, revision)
        if event is None:
            raise CognitiveError(f"Event not found: {event_id}@{revision}")
        if event.event_id in self._deprecated_events():
            self.index.mark_event_processed(event.key)
            return None
        if event.privacy_mode != "normal" and not self._model_is_local():
            # Private turns are never sent to a remote model.
            self.index.mark_event_processed(event.key)
            return None
        model_version = self.gateway.active_model_version("extract")
        commit_id = stable_id("cog", event.key, POLICY_VERSION, model_version)
        if self.drafting() and self.drafts.has_batch(commit_id):
            self.index.mark_event_processed(event.key)
            return None
        existing = self.repository.get_commit(commit_id)
        if existing:
            self._reindex(existing.memory_ids)
            self.index.mark_event_processed(event.key)
            return existing
        settings = self.runtime.settings()
        es = settings["extract"]
        spaces = list(dict.fromkeys([event.space, "user/shared"]))
        tools = self.repository.resolved_tools(event)
        earlier_limit = es["context_turns_backref"] if wants_earlier(event.user_text) else es["context_turns"]
        previous = self.index.previous_events(event, int(earlier_limit))
        query = f"{event.user_text}\n{event.assistant_text[:2000]}"
        if previous and (is_continuation(event.user_text) or len(shown_user_text(event.user_text)) < SHORT_INPUT_CHARS):
            # "直接修改 1+2+3" says nothing searchable; what it answers does.
            query = f"{previous[0].user_text}\n{previous[0].assistant_text[-2000:]}\n{query}"
        vector = await asyncio.to_thread(self.vector_for_text, query[:4000]) if self.vector_for_text else None
        visible = {e.id: e for e in self.index.entities_in(spaces)}
        linked_ids = link(query, visible.values())
        episodes = self._open_episodes(event)
        chosen = known_memories.select(
            self.recaller, self.index, query, spaces, Gate.from_settings(settings["recall"]), vector, linked_ids,
            self._just_shown(event, spaces, {}), episodes, self.repository.get_memory, int(es["known_chars"]))
        if self.drafting():
            chosen = known_memories.with_drafts(chosen, self.drafts, query, spaces, int(es["known_drafts"]))
        known = {memory_id: memory for memory_id, (memory, _) in chosen.items()}
        project = self.repository.get_project(event.project_id) if event.project_id else None
        payload = {
            "NOW": datetime.now().astimezone().isoformat(timespec="minutes"),
            "PROJECT": project.name if project else "",
            "CONTEXT": context_turns(previous, self.repository.resolved_tools, int(es["context_chars"])),
            "KNOWN_MEMORIES": [known_memories.entry(memory, via) for memory, via in chosen.values()],
            "KNOWN_ENTITIES": [{"name": visible[i].name, "type": visible[i].type, "aliases": visible[i].aliases}
                               for i in linked_ids[:30]],
            "KNOWN_CATEGORIES": self._known_categories(query, spaces),
            "KNOWN_EPISODES": [
                {"id": e.id, "title": e.title, "goal": e.goal, "status": e.status,
                 "recent_steps": [f"{s.kind}: {s.text}" for s in e.steps[-3:]]}
                for e in episodes
            ],
        }
        prompt = load_prompt("extract", self.home)
        room = max(int(es["min_segment_chars"]),
                   int(es["max_input_chars"]) - len(prompt) - len(json.dumps(payload, ensure_ascii=False)))
        segments = turn_segments(event, tools, room)
        if len(segments) > 1:
            self.runtime.audit("extract.split", {"event": event.key, "segments": len(segments)})
        proposals: list[Any] = []
        extra: dict[str, Any] = {"relations": [], "episode": None}
        for turn in segments:
            request = {**payload, "TURN": turn}
            if proposals:
                request["EARLIER_SEGMENTS"] = [str(p.get("content") or "") for p in proposals if isinstance(p, dict)]
            result = await self.gateway.generate_json("extract", prompt, request)
            found = result.get("memories", []) if isinstance(result, dict) else result
            if not isinstance(found, list):
                raise CognitiveError("extraction output must contain a memories list")
            proposals.extend(found)
            if isinstance(result, dict):
                if isinstance(result.get("relations"), list):
                    extra["relations"].extend(result["relations"])
                episode = result.get("episode")
                if isinstance(episode, dict) and str(episode.get("op") or "none").lower() != "none":
                    extra["episode"] = episode
        return self.apply_extraction(event, proposals, known, model_version, commit_id, extra=extra,
                                     max_proposals=MAX_PROPOSALS * len(segments))

    def _just_shown(self, event: SourceEvent, spaces: list[str], known: dict[str, Memory]) -> dict[str, Memory]:
        """Memories the Agent was given while answering this turn or the one before.

        A correction ("不对，已经换成 MySQL 了") is about what the Agent just said, and that came from these;
        a search on the correction's own words often misses them, so the old statement would stay current."""
        if not self.runtime or not event.session_id:
            return {}
        until = (event.occurred_at + JUST_SHOWN_GRACE).isoformat()
        shown: dict[str, Memory] = {}
        for memory_id in self.runtime.delivered_before(event.agent_id, event.session_id, until):
            if memory_id.startswith("draft_") and self.drafting():
                draft = self.drafts.get(memory_id)
                memory = draft.memory if draft is not None and not draft.night_id else None
            elif memory_id.startswith("mem_") and memory_id not in known:
                memory = self.repository.get_memory(memory_id)
            else:
                continue
            if memory is not None and memory.id not in known and memory.status in RECALLABLE and memory.space in spaces:
                shown[memory.id] = memory
        return shown

    def _known_categories(self, text: str, spaces: list[str]) -> list[str]:
        """Category names in these spaces: the ones this turn mentions first, then the most used."""
        counts = self.index.categories_in(spaces, [s.value for s in RECALLABLE])
        low = text.casefold()
        ranked = sorted(counts, key=lambda name: (name not in low, -counts[name], name))
        return ranked[:KNOWN_CATEGORIES_LIMIT]

    def _open_episodes(self, event: SourceEvent, limit: int = 5) -> list[Episode]:
        """Ongoing episodes this turn may continue: same space, newest first, this session's first."""
        episodes = [e for e in self.index.episodes_in([event.space]) if e.status == "ongoing"]
        episodes.sort(key=lambda e: (not any(s.agent_id == event.agent_id for s in e.steps[-1:]), -e.updated_at.timestamp()))
        return episodes[:limit]

    @staticmethod
    def _validated_claim(proposal: dict, content: str, evidence: list[Evidence], event: SourceEvent,
                         memory_type: str) -> Claim | None:
        """Classify who a proposal is about; drop the cases that would misattribute an Agent action."""
        claim = _claim(proposal.get("claim"))
        if claim == Claim.user_instruction:
            # A request is the user's own words; it needs user evidence like any user fact.
            return Claim.user_instruction if _grounds_user_claim(content, evidence, event) else None
        if claim == Claim.agent_action:
            if not any(item.role in ("assistant", "tool") for item in evidence):
                # The model called the user's request an Agent action: it is still the user's instruction.
                return Claim.user_instruction if any(item.role == "user" for item in evidence) else None
            if memory_type not in AGENT_ACTION_TYPES or USER_SUBJECT.search(content):
                # An Agent operation does not belong in durable user facts/preferences.
                return None
            return Claim.agent_action
        if claim == Claim.agent_observation:
            # An observation of system state comes from the Agent or a tool; what the user says is not one.
            if (memory_type != "event" or not any(item.role in ("assistant", "tool") for item in evidence)
                    or USER_SUBJECT.search(content)):
                return None
            return Claim.agent_observation
        if not _grounds_user_claim(content, evidence, event):
            return None
        return Claim.user_fact

    def _evidence(self, event: SourceEvent, raw: Any) -> list[Evidence]:
        sources = {
            "user": _norm(event.user_text),
            "assistant": _norm(event.assistant_text),
            "tool": _norm(tool_records.searchable(self.repository.resolved_tools(event))),
        }
        result: list[Evidence] = []
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role", "user"))
            quote = _norm(str(item.get("quote", "")))
            if role in sources and len(quote) >= 4 and quote in sources[role]:
                result.append(Evidence(event_id=event.event_id, revision=event.revision, role=role, quote=quote[:400]))
        return result[:3]

    def apply_extraction(self, event: SourceEvent, proposals: list[Any], known: dict[str, Memory],
                         model_version: str, commit_id: str | None = None, extra: dict | None = None,
                         max_proposals: int = MAX_PROPOSALS) -> CognitiveCommit:
        with self.repository.transaction():
            return self._apply_extraction(event, proposals, known, model_version, commit_id, extra or {}, max_proposals)

    def _apply_extraction(self, event: SourceEvent, proposals: list[Any], known: dict[str, Memory],
                          model_version: str, commit_id: str | None, extra: dict,
                          max_proposals: int = MAX_PROPOSALS) -> CognitiveCommit:
        changes = Changes(self.repository, self.drafts if self.drafting() else None)
        for proposal in proposals[:max_proposals]:
            if not isinstance(proposal, dict):
                continue
            op = str(proposal.get("op") or "add").lower()
            content = _norm(str(proposal.get("content") or ""))
            evidence = self._evidence(event, proposal.get("evidence"))
            if not evidence:
                continue
            try:
                epistemic = Epistemic(str(proposal.get("epistemic") or "explicit"))
            except ValueError:
                epistemic = Epistemic.explicit
            conditions = _norm(str(proposal.get("conditions") or ""))[:300]
            if epistemic == Epistemic.inferred and not conditions:
                continue
            memory_type = str(proposal.get("type") or "fact").lower()
            claim = self._validated_claim(proposal, content, evidence, event, memory_type)
            if claim is None:
                continue
            if epistemic == Epistemic.inferred and claim in AGENT_CLAIMS:
                continue
            target_id = proposal.get("target_id")
            target = changes.current(target_id, known[target_id]) if isinstance(target_id, str) and target_id in known else None
            if op not in ("add", "support", "update", "supersede", "dispute") or (op != "add" and target is None):
                op = "add"
            if op in ("supersede", "dispute") and (claim == Claim.agent_action or (
                    (claim == Claim.agent_observation) != (target.claim == Claim.agent_observation))):
                # Activity records may be stored, but they never retire or contest a user memory.
                op = "add"
            if op in ("support", "update"):
                if claim == Claim.agent_action:
                    # An Agent operation must not confirm or rewrite a durable memory.
                    continue
                if (claim == Claim.agent_observation) != (target.claim == Claim.agent_observation):
                    # Observations only merge with observations: they never confirm or rewrite user memories.
                    continue
                updated = target.model_copy(deep=True)
                if event.privacy_mode == "local_only":
                    updated.sync_remote = False
                self._merge_evidence(updated, evidence, proposal.get("keywords"))
                updated.entities = list(dict.fromkeys(
                    [*updated.entities, *self._entities(event, proposal.get("entities"), updated.space, changes)]))
                if op == "update" and content:
                    updated.content = content
                    updated.conditions = conditions or updated.conditions
                    updated.confidence = max(updated.confidence, self._confidence(proposal))
                    updated = updated.model_copy(update=parse_understanding(proposal))
                if updated.status == MemoryStatus.review:
                    updated.status = MemoryStatus.active
                changes.put(updated, op)
                continue
            if not content:
                continue
            memory = self._new_memory(event, proposal, content, epistemic, conditions, evidence, model_version, claim)
            memory.entities = self._entities(event, proposal.get("entities"), memory.space, changes)
            same = changes.current(memory.id)
            if same is not None and same.status in RECALLABLE:
                updated = same.model_copy(deep=True)
                if event.privacy_mode == "local_only":
                    updated.sync_remote = False
                self._merge_evidence(updated, evidence, proposal.get("keywords"))
                updated.entities = list(dict.fromkeys([*updated.entities, *memory.entities]))
                # The same statement again: understanding it did not have yet is filled in, never replaced.
                updated = updated.model_copy(update={k: v for k, v in parse_understanding(proposal).items()
                                                     if v and not getattr(updated, k)})
                changes.put(updated, "support")
                continue
            if op == "supersede":
                old = target.model_copy(deep=True)
                old.status, old.status_reason = MemoryStatus.superseded, f"被 {memory.id} 取代"
                memory.relations.append(Relation(type="supersedes", target_id=old.id))
                changes.put(old, "superseded")
            elif op == "dispute":
                old = target.model_copy(deep=True)
                old.status, old.status_reason = MemoryStatus.disputed, f"与 {memory.id} 矛盾"
                memory.status = MemoryStatus.disputed
                memory.relations.append(Relation(type="contradicts", target_id=old.id))
                changes.put(old, "disputed")
            changes.put(memory, op)
        self._apply_relations(event, extra.get("relations"), changes)
        self._apply_episode(event, extra.get("episode"), changes)
        return self._save(
            changes, kind="extract", actor=event.agent_id, event_refs=[event.key], commit_id=commit_id,
            model_version=model_version, sync_remote=event.privacy_mode == "normal",
        )[0]

    def _entities(self, event: SourceEvent, raw: Any, space: str, changes: Changes) -> list[str]:
        """Resolve proposed entities: reuse a visible entity of the same type sharing a name or alias, else create one."""
        turn = f"{event.user_text}\n{event.assistant_text}\n{tool_records.searchable(self.repository.resolved_tools(event))}".casefold()
        spaces = list(dict.fromkeys([space, "user/shared"]))
        ids: list[str] = []
        for item in (raw if isinstance(raw, list) else [])[:8]:
            if not isinstance(item, dict):
                continue
            name = _norm(str(item.get("name") or ""))[:60]
            # Names must come from this turn, not from the model's imagination.
            if not linkable(name) or normalize(name) not in turn:
                continue
            entity_type = str(item.get("type") or "other").lower()
            entity_type = entity_type if entity_type in ENTITY_TYPES else "other"
            aliases = [a for a in (_norm(str(x))[:60] for x in item.get("aliases") or []) if linkable(a)][:5] \
                if isinstance(item.get("aliases"), list) else []
            names = {normalize(n) for n in [name, *aliases]}
            pool = {e.id: e for e in self.index.find_entities(list(names), spaces)}
            pool.update({e.id: e for e in changes.entities.values()
                         if e.space in spaces and names & {normalize(n) for n in e.names()}})
            same = sorted((e for e in pool.values() if e.type == entity_type), key=lambda e: e.space != space)
            if same:
                entity = same[0].model_copy(deep=True)
            else:
                entity = Entity(id=entity_id_for(space, entity_type, name), name=name, type=entity_type, space=space,
                                sync_remote=event.privacy_mode == "normal")
            before = entity.model_dump(exclude={"updated_at"})
            # A private turn may use a shared entity but never adds its words to it.
            if event.privacy_mode == "normal" or not entity.sync_remote:
                known = {normalize(n) for n in entity.names()}
                for alias in [name, *aliases]:
                    if normalize(alias) not in known and len(entity.aliases) < 10:
                        entity.aliases.append(alias)
                        known.add(normalize(alias))
                if not entity.description:
                    entity.description = truncate(_norm(str(item.get("description") or "")), 120)
                entity.sync_remote = entity.sync_remote or event.privacy_mode == "normal"
            if entity.model_dump(exclude={"updated_at"}) != before or entity.id not in pool:
                changes.entities[entity.id] = entity
            ids.append(entity.id)
        return list(dict.fromkeys(ids))

    def _apply_episode(self, event: SourceEvent, raw: Any, changes: Changes) -> None:
        """Start an episode or add this turn as its next step. Each step needs a verbatim quote."""
        if not isinstance(raw, dict) or str(raw.get("op") or "").lower() not in ("new", "continue"):
            return
        step = raw.get("step") if isinstance(raw.get("step"), dict) else {}
        evidence = self._evidence(event, [{"role": step.get("role", "user"), "quote": step.get("quote", "")}])
        text = _norm(str(step.get("text") or ""))[:300]
        if not evidence or not text:
            return
        private = event.privacy_mode != "normal"
        target = None
        target_id = raw.get("target_id")
        if str(raw.get("op")).lower() == "continue" and isinstance(target_id, str):
            target = changes.episodes.get(target_id) or self.repository.get_episode(target_id)
            # A private turn never adds its words to an episode that is shared.
            if target is None or target.space != event.space or target.status != "ongoing" or (private and target.sync_remote):
                target = None
        if target is None:
            title = _norm(str(raw.get("title") or ""))[:80] or truncate(text, 40)
            episode_id = stable_id("ep", event.space, event.session_id, title)
            target = changes.episodes.get(episode_id) or self.repository.get_episode(episode_id)
        if target is None:
            previous = [e for e in self.index.episodes_in([event.space]) if e.status != "deprecated"]
            episode = Episode(
                id=episode_id, title=title, goal=_norm(str(raw.get("goal") or ""))[:300],
                space=event.space, project_id=event.project_id, source_agent=event.agent_id, sync_remote=not private,
                started_at=event.occurred_at, follows=max(previous, key=lambda e: e.started_at).id if previous else "",
            )
        else:
            episode = target.model_copy(deep=True)
        if event.event_id not in episode.event_ids():
            kind = str(step.get("kind") or "note").lower()
            episode.steps.append(EpisodeStep(order=len(episode.steps) + 1, kind=kind if kind in STEP_KINDS else "note",
                                             text=text, event_id=event.event_id, revision=event.revision,
                                             quote=evidence[0].quote, agent_id=event.agent_id, at=event.occurred_at))
        status = str(raw.get("status") or "").lower()
        if status in EPISODE_STATUSES and status != "deprecated":
            episode.status = status
        if _norm(str(raw.get("outcome") or "")):
            episode.outcome = _norm(str(raw["outcome"]))[:300]
        learned = [m for m, _ in changes.items.values() if m.space == episode.space and m.status in RECALLABLE]
        episode.memory_ids = list(dict.fromkeys([*episode.memory_ids, *(m.id for m in learned)]))
        episode.entities = list(dict.fromkeys([*episode.entities, *(e for m in learned for e in m.entities)]))
        episode.updated_at = utcnow()
        changes.episodes[episode.id] = episode

    def _entity_named(self, name: Any, space: str, changes: Changes) -> Entity | None:
        key = normalize(str(name or ""))
        if not linkable(key):
            return None
        staged = [e for e in changes.entities.values() if key in {normalize(n) for n in e.names()}]
        found = staged or self.index.find_entities([key], list(dict.fromkeys([space, "user/shared"])))
        return sorted(found, key=lambda e: e.space != space)[0] if found else None

    def _apply_relations(self, event: SourceEvent, raw: Any, changes: Changes) -> None:
        """subject —predicate→ object between entities named in this turn; a replaced relation is ended, not deleted."""
        today = event.occurred_at.date().isoformat()
        for item in (raw if isinstance(raw, list) else [])[:6]:
            if not isinstance(item, dict):
                continue
            subject = self._entity_named(item.get("subject"), event.space, changes)
            obj = self._entity_named(item.get("object"), event.space, changes)
            predicate = _norm(str(item.get("predicate") or ""))[:40]
            evidence = self._evidence(event, [{"role": item.get("role", "user"), "quote": item.get("quote", "")}])
            if not subject or not obj or subject.id == obj.id or not predicate or not evidence:
                continue
            space = subject.space if subject.space == obj.space else event.space
            relation_id = stable_id("rel", space, subject.id, normalize(predicate), obj.id)
            relation = changes.relations.get(relation_id) or self.repository.get_relation(relation_id)
            relation = relation.model_copy(deep=True) if relation else EntityRelation(
                id=relation_id, subject=subject.id, predicate=predicate, object=obj.id, space=space, valid_from=today,
                source_agent=event.agent_id, sync_remote=event.privacy_mode == "normal")
            relation.status, relation.valid_to, relation.updated_at = "active", "", utcnow()
            self._merge_evidence(relation, evidence)
            if item.get("replaces_previous"):
                # "李娜 负责 首页" replaces "张伟 负责 首页"; "支付服务 依赖 Stripe" replaces "支付服务 依赖 Polar".
                for other in self.index.relations_in([space]) + list(changes.relations.values()):
                    if (normalize(other.predicate) == normalize(predicate) and other.id != relation.id and other.status == "active"
                            and (other.subject == subject.id) != (other.object == obj.id)):
                        ended = (changes.relations.get(other.id) or other).model_copy(deep=True)
                        ended.status, ended.valid_to, ended.updated_at = "ended", today, utcnow()
                        changes.relations[ended.id] = ended
            changes.relations[relation.id] = relation

    @staticmethod
    def _confidence(proposal: dict) -> float:
        value = proposal.get("confidence", 0.8)
        return min(1.0, max(0.0, float(value))) if isinstance(value, (int, float)) else 0.8

    @staticmethod
    def _merge_evidence(memory: Memory, evidence: list[Evidence], keywords: Any = None) -> None:
        seen = {(e.event_id, e.revision, e.quote) for e in memory.evidence}
        for item in evidence:
            if (item.event_id, item.revision, item.quote) not in seen:
                memory.evidence.append(item)
        memory.evidence = memory.evidence[-20:]
        if isinstance(keywords, list):
            memory.keywords = list(dict.fromkeys([*memory.keywords, *[str(k)[:40] for k in keywords if k]]))[:16]

    def _new_memory(self, event: SourceEvent, proposal: dict, content: str, epistemic: Epistemic, conditions: str,
                    evidence: list[Evidence], model_version: str, claim: Claim = Claim.user_fact) -> Memory:
        memory_type = str(proposal.get("type") or "fact").lower()
        memory_type = memory_type if memory_type in MEMORY_TYPES else "fact"
        space = "user/shared" if proposal.get("scope") == "user" or not event.project_id else event.space
        valid_to = proposal.get("valid_to")
        valid_to = valid_to if isinstance(valid_to, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", valid_to) else None
        keywords = [str(k)[:40] for k in proposal.get("keywords", []) if k] if isinstance(proposal.get("keywords"), list) else []
        return Memory(
            id=memory_id_for(space, content),
            type=memory_type,
            content=content,
            space=space,
            project_id=event.project_id if space != "user/shared" else "",
            epistemic=epistemic,
            claim=claim,
            confidence=self._confidence(proposal),
            conditions=conditions,
            valid_to=valid_to,
            evidence=evidence,
            relations=[Relation(type="derived_from", target_id=event.event_id)],
            keywords=keywords[:12],
            source_agent=event.agent_id,
            model_version=model_version,
            sync_remote=event.privacy_mode != "local_only",
            embedding_policy=event.embedding_policy,
            is_temporary=bool(proposal.get("is_temporary")),
            # When it was said, not when the background worker got to it: timelines and "上周" depend on it.
            created_at=event.occurred_at,
            **parse_understanding(proposal),
        )

    # ================================================================== commit plumbing
    def _commit(self, changes: Changes, *, kind: str, actor: str, event_refs: Iterable[str] = (),
                commit_id: str | None = None, model_version: str = "", sync_remote: bool = True,
                reason: str = "", touch: bool = True) -> tuple[CognitiveCommit, list[MemoryRevision]]:
        """touch=False keeps each memory's updated_at: annotating an old memory must not make it look recent."""
        with self.repository.transaction():
            return self._commit_locked(changes, kind, actor, list(event_refs), commit_id, model_version, sync_remote,
                                       reason, touch)

    def _save(self, changes: Changes, *, kind: str, actor: str, event_refs: Iterable[str] = (),
              commit_id: str | None = None, model_version: str = "", sync_remote: bool = True,
              reason: str = "") -> tuple[CognitiveCommit, list[MemoryRevision]]:
        """Daytime changes: drafts for the night when drafts are on, otherwise a commit as before."""
        if not self.drafting():
            return self._commit(changes, kind=kind, actor=actor, event_refs=event_refs, commit_id=commit_id,
                                model_version=model_version, sync_remote=sync_remote, reason=reason)
        return self._stage(changes, kind, actor, list(event_refs), commit_id, model_version, sync_remote, reason)

    def _stage(self, changes: Changes, kind: str, actor: str, event_refs: list[str], commit_id: str | None,
               model_version: str, sync_remote: bool, reason: str) -> tuple[CognitiveCommit, list[MemoryRevision]]:
        """Write the proposed changes to drafts.db; formal memories, Git and the index stay as they are."""
        batch = commit_id or stable_id("batch", kind, actor, iso_now(), *sorted(changes.items))
        drafts, revisions = [], []
        for memory, why in changes.items.values():
            current = self.repository.get_memory(memory.id)
            target = memory.id if current else _proposal_target(memory)
            draft = draft_for(batch, "memory", why, memory.id, memory.model_dump(mode="json"), target_id=target,
                              base_revision=current.revision if current else None, event_refs=event_refs,
                              agent_id=actor, space=memory.space, reason=reason)
            drafts.append(draft)
            revisions.append(MemoryRevision(
                id=draft.id, memory_id=memory.id, revision=current.revision if current else 1,
                base_revision=current.revision if current else None,
                reason=f"待夜间确认：{reason or OP_LABELS.get(why, why)}", memory=memory, actor=actor))
        docs = [("episode", changes.episodes), ("relation", changes.relations)]
        if changes:
            docs.insert(0, ("entity", changes.entities))
        for doc_kind, items in docs:
            for doc in items.values():
                drafts.append(draft_for(batch, doc_kind, "put", doc.id, doc.model_dump(mode="json"),
                                        event_refs=event_refs, agent_id=actor, space=doc.space))
        self.drafts.add(drafts, turn_keys=event_refs, batch_id=batch)
        for key in event_refs:
            # Extracted into drafts: the raw-turn route no longer offers it, and it is not extracted again.
            self.index.mark_event_processed(key)
        summary = dict(changes.summary)
        if drafts:
            self.runtime.audit("drafts.staged", {"batch": batch, "kind": kind, "summary": summary, "actor": actor})
        commit = CognitiveCommit(id=batch, kind=kind, event_refs=event_refs, memory_ids=list(changes.items),
                                 revision_ids=[r.id for r in revisions], episode_ids=list(changes.episodes),
                                 relation_ids=list(changes.relations), summary=summary, actor=actor,
                                 model_version=model_version, sync_remote=sync_remote)
        return commit, revisions

    def _relocate_memory_storage(self, current: Memory, updated: Memory) -> None:
        """Move current/revision JSON together when repository privacy paths change."""
        if current.sync_remote == updated.sync_remote:
            return
        old_memory_base = "memories" if current.sync_remote else "private_memories"
        new_memory_base = "private_memories" if current.sync_remote else "memories"
        old_revision_base = "revisions" if current.sync_remote else "private_revisions"
        new_revision_base = "private_revisions" if current.sync_remote else "revisions"
        old_memory = self.repository.root / old_memory_base / f"{current.id}.json"
        new_memory = self.repository.root / new_memory_base / f"{current.id}.json"
        if old_memory.exists():
            new_memory.parent.mkdir(parents=True, exist_ok=True)
            old_memory.replace(new_memory)
        old_revisions = self.repository.root / old_revision_base / current.id
        new_revisions = self.repository.root / new_revision_base / current.id
        if old_revisions.exists():
            new_revisions.mkdir(parents=True, exist_ok=True)
            for path in old_revisions.glob("*.json"):
                path.replace(new_revisions / path.name)
            old_revisions.rmdir()

    def _commit_locked(self, changes: Changes, kind: str, actor: str, event_refs: list[str], commit_id: str | None,
                       model_version: str, sync_remote: bool, reason: str,
                       touch: bool = True) -> tuple[CognitiveCommit, list[MemoryRevision]]:
        revisions: list[MemoryRevision] = []
        if kind == "consolidate":
            conflicts = []
            for memory_id, base_revision in changes.base_revisions.items():
                current = self.repository.get_memory(memory_id)
                current_revision = current.revision if current else None
                if current_revision != base_revision:
                    conflicts.append(memory_id)
            if conflicts:
                # Model proposals are based on one snapshot. Skip the whole staged batch
                # rather than partially applying merges to memories that have since changed.
                changes.items.clear()
                changes.summary.clear()
                self.runtime.audit("cognitive.consolidate.conflict", {"memory_ids": sorted(conflicts), "actor": actor})
        if not changes:
            changes.entities.clear()
        for entity in changes.entities.values():
            entity.updated_at = utcnow()
            self.repository.put_entity(entity)
        for episode in changes.episodes.values():
            self.repository.put_episode(episode)
            changes.summary["episode"] += 1
        for relation in changes.relations.values():
            self.repository.put_relation(relation)
            changes.summary["relation"] += 1
        for memory, why in changes.items.values():
            current = self.repository.get_memory(memory.id)
            memory.revision = current.revision + 1 if current else 1
            if current:
                memory.created_at = current.created_at
            if touch or not current:
                memory.updated_at = utcnow()
            memory.policy_version = POLICY_VERSION
            revision = MemoryRevision(
                id=stable_id("rev", memory.id, str(memory.revision), content_hash(memory.model_dump(mode="json"))),
                memory_id=memory.id, revision=memory.revision,
                base_revision=current.revision if current else None,
                reason=reason or OP_LABELS.get(why, why), memory=memory, actor=actor,
            )
            self.repository.put_revision(revision)
            if current:
                self._relocate_memory_storage(current, memory)
            self.repository.put_memory(memory)
            revisions.append(revision)
        summary = dict(changes.summary)
        commit = CognitiveCommit(
            id=commit_id or stable_id("cog", kind, actor, iso_now(), *sorted(changes.items)),
            kind=kind, event_refs=event_refs, memory_ids=list(changes.items), revision_ids=[r.id for r in revisions],
            episode_ids=list(changes.episodes), relation_ids=list(changes.relations),
            summary=summary, actor=actor, model_version=model_version,
            sync_remote=sync_remote and all(memory.sync_remote for memory, _ in changes.items.values())
            and all(doc.sync_remote for doc in [*changes.episodes.values(), *changes.relations.values()]),
        )
        self.repository.put_commit(commit)
        if not changes and kind == "extract":
            # Most turns hold nothing worth remembering; the record rides along with the next commit.
            for key in event_refs:
                self.index.mark_event_processed(key)
            return commit, revisions
        label = "、".join(f"{OP_LABELS.get(k, k)} {v}" for k, v in summary.items()) or "无记忆变化"
        title = {"extract": "认知提交", "explicit": "显式记忆", "consolidate": "睡眠整理", "revise": "修订"}.get(kind, kind)
        commit.repository_head = self.repository.commit(
            f"{title}：{label}" + (f"（{reason}）" if reason else ""), author=actor,
            trailers={"Kind": kind, "Events": ", ".join(event_refs)[:500], "Memories": ", ".join(changes.items)[:800],
                      "Model": model_version},
        )
        for entity in changes.entities.values():
            self.index.upsert_entity(entity)
        for memory, _ in changes.items.values():
            self.index.upsert_memory(memory)
        for episode in changes.episodes.values():
            self.index.upsert_episode(episode)
        for relation in changes.relations.values():
            self.index.upsert_relation(relation)
        for key in event_refs:
            self.index.mark_event_processed(key)
        self.index.set_watermark(commit.repository_head)
        self.runtime.audit(f"cognitive.{kind}", {"commit_id": commit.id, "summary": summary, "actor": actor})
        return commit, revisions

    def _reindex(self, memory_ids: Iterable[str]) -> None:
        for memory_id in memory_ids:
            memory = self.repository.get_memory(memory_id)
            if memory:
                self.index.upsert_memory(memory)

    # ================================================================== explicit memory
    @_locked
    def remember(self, agent_id: str, content: str, space: str, project_id: str = "", session_id: str = "manual",
                 memory_type: str = "fact", device_id: str = "", sync_remote: bool = True,
                 embedding_policy: str = "inherit") -> CognitiveCommit:
        content = redact_text(_norm(content))
        if not content:
            raise CognitiveError("content is empty")
        event = SourceEvent(
            event_id=stable_id("evt", agent_id, session_id, "explicit", content, iso_now()),
            agent_id=agent_id, session_id=session_id, space=space, project_id=project_id, device_id=device_id,
            occurred_at=utcnow(), user_text=content, kind="explicit",
            privacy_mode="normal" if sync_remote else "local_only", embedding_policy=embedding_policy,
        )
        # The user's own words are evidence; with drafts on they go to Git now and the memory waits for the night.
        self.ingest_many([event], author=agent_id, commit=self.drafting())
        return self._save(self._remember_changes(event, memory_type), kind="explicit", actor=agent_id,
                          event_refs=[event.key], sync_remote=sync_remote)[0]

    def _remember_changes(self, event: SourceEvent, memory_type: str = "fact") -> Changes:
        content, space, sync_remote = event.user_text, event.space, event.privacy_mode == "normal"
        agent_id, project_id, embedding_policy = event.agent_id, event.project_id, event.embedding_policy
        changes = Changes(self.repository)
        evidence = [Evidence(event_id=event.event_id, revision=event.revision, role="user", quote=content[:400])]
        memory_id = memory_id_for(space, content)
        existing = self.repository.get_memory(memory_id)
        if existing is not None and existing.status in RECALLABLE:
            updated = existing.model_copy(deep=True)
            self._merge_evidence(updated, evidence)
            changes.put(updated, "support")
        else:
            memory_type = memory_type if memory_type in MEMORY_TYPES else "fact"
            memory = Memory(
                id=memory_id, type=memory_type,
                content=content, space=space, project_id=project_id, epistemic=Epistemic.explicit, confidence=1.0,
                evidence=evidence, relations=[Relation(type="derived_from", target_id=event.event_id)], source_agent=agent_id,
                sync_remote=sync_remote, embedding_policy=embedding_policy,
            )
            if existing is not None:
                memory.created_at = existing.created_at
            changes.put(memory, "explicit")
        return changes

    @_locked
    def recover_drafts(self) -> dict[str, int]:
        """After drafts.db is lost: stage again every turn no cognitive commit and no draft accounts for.

        Conversation turns are extracted again; an explicit "remember" is rebuilt from its own words.
        Corrections and forgets made since the last night leave no turn in Git and cannot be recovered."""
        if not self.drafting():
            return {"extract": 0, "explicit": 0}
        handled = processed_keys(self.repository) | self.drafts.turn_keys()
        gone = self._deprecated_events()
        latest: dict[str, SourceEvent] = {}
        for event in self.repository.list_events():
            latest[event.event_id] = event  # sorted oldest first; the last revision wins
        counts = {"extract": 0, "explicit": 0}
        for event in latest.values():
            if event.key in handled or event.event_id in gone:
                continue
            if event.kind == "explicit":
                self._stage(self._remember_changes(event), "explicit", event.agent_id, [event.key], None, "",
                            event.privacy_mode == "normal", "从原始记录恢复")
                counts["explicit"] += 1
            else:
                # A distinct payload: the finished job for this turn would otherwise swallow the new one.
                self.runtime.enqueue("extract", {"event_id": event.event_id, "revision": event.revision,
                                                 "recover": iso_now()})
                counts["extract"] += 1
        self.runtime.audit("drafts.recovered", counts)
        return counts

    # ================================================================== corrections
    @_locked
    def revise(self, memory_id: str, actor: str, reason: str, content: str | None = None,
               status: MemoryStatus | None = None, base_revision: int | None = None,
               conditions: str | None = None) -> MemoryRevision:
        current = self.repository.get_memory(memory_id)
        if current is None:
            raise CognitiveError(f"Memory not found: {memory_id}")
        if base_revision is not None and current.revision != base_revision:
            raise CognitiveError(f"Revision conflict: expected {base_revision}, current {current.revision}")
        updated = current.model_copy(deep=True)
        if content is not None and _norm(content):
            updated.content = redact_text(_norm(content))
            updated.epistemic = Epistemic.explicit
        if conditions is not None:
            updated.conditions = _norm(conditions)
        if status is not None:
            updated.status = status
            updated.status_reason = reason
        changes = Changes(self.repository)
        changes.put(updated, "revise")
        _, revisions = self._save(changes, kind="revise", actor=actor, reason=reason)
        return revisions[0]

    @_locked
    def deprecate(self, memory_id: str, actor: str, reason: str = "用户弃用") -> list[MemoryRevision]:
        current = self.repository.get_memory(memory_id)
        if current is None:
            raise CognitiveError(f"Memory not found: {memory_id}")
        changes = Changes(self.repository)
        deprecated = current.model_copy(deep=True)
        deprecated.status, deprecated.status_reason = MemoryStatus.deprecated, reason
        changes.put(deprecated, "deprecate")
        self._cascade(changes, [memory_id])
        return self._save(changes, kind="revise", actor=actor, reason=reason)[1]

    @_locked
    def deprecate_event(self, event_id: str, actor: str, reason: str = "来源对话被弃用") -> list[MemoryRevision]:
        event = self.repository.get_event(event_id)
        if event is None:
            raise CognitiveError(f"Event not found: {event_id}")
        self._put_event_deprecation(event, reason, actor)
        self.index.mark_event_deprecated(event_id)
        if self.drafts is not None:
            # Forgetting a turn is about the raw words themselves: it takes effect now, drafts from it included.
            self.drafts.cancel_from_event(event_id)
        gone = self._deprecated_events()
        changes = Changes(self.repository)
        fully: list[str] = []
        for memory in self.index.memories_citing_event(event_id):
            if memory.status not in RECALLABLE:
                continue
            updated = memory.model_copy(deep=True)
            if memory.event_ids() - gone:
                updated.status, updated.status_reason = MemoryStatus.review, f"部分来源被弃用：{event_id}"
                changes.put(updated, "review")
            else:
                updated.status, updated.status_reason = MemoryStatus.deprecated, f"全部来源被弃用：{event_id}"
                changes.put(updated, "deprecate")
                fully.append(memory.id)
        self._cascade(changes, fully)
        for episode in self.index.episodes_in(None):
            if event_id in episode.event_ids() and episode.status != "deprecated":
                updated = episode.model_copy(deep=True)
                updated.steps = [s for s in updated.steps if s.event_id not in gone]
                if not updated.steps:
                    updated.status = "deprecated"
                changes.episodes[updated.id] = updated
        for relation in self.index.relations_in(None):
            if relation.status != "deprecated" and any(e.event_id == event_id for e in relation.evidence):
                updated = relation.model_copy(deep=True)
                updated.evidence = [e for e in updated.evidence if e.event_id not in gone]
                if not updated.evidence:
                    updated.status = "deprecated"
                changes.relations[updated.id] = updated
        return self._commit(changes, kind="revise", actor=actor, reason=reason,
                            sync_remote=event.privacy_mode == "normal")[1]

    def _cascade(self, changes: Changes, roots: list[str]) -> None:
        """Memories consolidated from deprecated memories are deprecated (all sources gone) or reviewed."""
        frontier = list(roots)
        visited: set[str] = set()
        while frontier:
            source_id = frontier.pop()
            if source_id in visited:
                continue
            visited.add(source_id)
            for dependent_id in self.index.dependents(source_id):
                dependent = changes.current(dependent_id)
                if dependent is None or dependent.status not in RECALLABLE:
                    continue
                alive = [s for s in dependent.derived_from
                         if ((m := changes.current(s)) is not None and m.status in RECALLABLE)
                         or ((e := changes.episodes.get(s) or self.repository.get_episode(s)) is not None and e.status != "deprecated")]
                updated = dependent.model_copy(deep=True)
                if alive:
                    updated.status, updated.status_reason = MemoryStatus.review, f"来源 {source_id} 被弃用"
                    changes.put(updated, "review")
                else:
                    updated.status, updated.status_reason = MemoryStatus.deprecated, "全部来源被弃用"
                    changes.put(updated, "deprecate")
                    if dependent_id not in visited:
                        frontier.append(dependent_id)

    @_locked
    def undo(self, memory_id: str, actor: str) -> MemoryRevision:
        if self.drafting() and (withdrawn := self.drafts.cancel_user_drafts(memory_id)):
            # Today's own correction is taken back before the night sees it; nothing formal changed.
            self.runtime.audit("drafts.withdrawn", {"memory_id": memory_id, "drafts": [d.id for d in withdrawn],
                                                    "actor": actor})
            current = self.repository.get_memory(memory_id) or withdrawn[-1].memory
            return MemoryRevision(id=withdrawn[-1].id, memory_id=memory_id, revision=current.revision,
                                  base_revision=current.revision, reason="撤销今天尚未确认的修改", memory=current,
                                  actor=actor)
        revisions = self.repository.list_revisions(memory_id)
        if len(revisions) < 2:
            raise CognitiveError("No previous revision to restore")
        restored = revisions[-2].memory.model_copy(deep=True)
        restored.status_reason = f"撤销第 {revisions[-1].revision} 版的修改"
        changes = Changes(self.repository)
        changes.put(restored, "undo")
        return self._save(changes, kind="revise", actor=actor, reason=restored.status_reason)[1][0]

    # ================================================================== consolidation ("sleep")
    async def consolidate(self, actor: str | None = None) -> dict[str, Any]:
        actor = actor or self.system_author
        if not self.gateway.configured("consolidate"):
            return {"status": "skipped", "reason": "no_model"}
        settings = self.runtime.settings()["consolidate"]
        local_model = self._model_is_local("consolidate")
        since = self.runtime.get_config("last_consolidated_at", "")
        recent = self.index.memories_updated_since(since, [s.value for s in RECALLABLE])
        recent += self.index.memories_updated_since("", [MemoryStatus.review.value])
        by_space: dict[tuple[str, bool], dict[str, Memory]] = {}
        for memory in recent:
            if memory.claim in AGENT_CLAIMS:
                # Activity records must not come back into recall as insights.
                continue
            if not local_model and not memory.sync_remote:
                continue
            if memory.source_agent == actor and memory.layer == "core" and memory.status != MemoryStatus.review:
                continue
            by_space.setdefault((memory.space, memory.sync_remote), {})[memory.id] = memory
        # Finished processes are a source of experience too.
        finished: dict[tuple[str, bool], dict[str, Episode]] = {}
        for episode in self.index.episodes_in(None):
            if (episode.status in ("succeeded", "failed", "abandoned") and episode.updated_at.isoformat() > since
                    and (local_model or episode.sync_remote)):
                finished.setdefault((episode.space, episode.sync_remote), {})[episode.id] = episode
                by_space.setdefault((episode.space, episode.sync_remote), {})
        changes = Changes(self.repository)
        spaces_done = 0
        for (space, sync_remote), memories in by_space.items():
            episodes = finished.get((space, sync_remote), {})
            batch = list(memories.values())[-settings["max_memories"]:]
            pool: dict[str, Memory] = {m.id: m for m in batch}
            for memory in batch:
                vector = self.vector_for_memory(memory) if self.vector_for_memory else None
                for hit in self.recaller.search(memory.searchable_text(), [space], limit=settings["related_k"], vector=vector):
                    if hit.memory.sync_remote == sync_remote:
                        pool.setdefault(hit.memory.id, hit.memory)
            if len(pool) < 2 and not episodes and not any(m.status == MemoryStatus.review for m in pool.values()):
                continue
            project = self.repository.get_project(space.removeprefix("project/")) if space.startswith("project/") else None
            payload = {
                "NOW": datetime.now().astimezone().isoformat(timespec="minutes"),
                "PROJECT": project.name if project else "",
                "MEMORIES": [
                    {"id": m.id, "type": m.type, "content": m.content, "conditions": m.conditions, "status": m.status.value,
                     "layer": m.layer, "updated": m.updated_at.date().isoformat(), "sources": [m.source_agent],
                     "evidence_count": len(m.evidence)}
                    for m in list(pool.values())[:100]
                ],
                "EPISODES": [
                    {"id": e.id, "title": e.title, "goal": e.goal, "status": e.status, "outcome": e.outcome,
                     "steps": [f"{s.kind}: {s.text}" for s in e.steps[:20]]}
                    for e in list(episodes.values())[:20]
                ],
            }
            result = await self.gateway.generate_json("consolidate", load_prompt("consolidate", self.home), payload)
            if isinstance(result, dict):
                self._apply_consolidation(changes, result, pool, space, actor, episodes)
            spaces_done += 1
        commit = None
        if changes:
            commit, _ = self._commit(changes, kind="consolidate", actor=actor,
                                     model_version=self.gateway.active_model_version("consolidate"),
                                     reason=f"{datetime.now().date().isoformat()}")
        self.runtime.set_config("last_consolidated_at", iso_now())
        return {"status": "ok", "spaces": spaces_done, "summary": dict(changes.summary), "commit": commit.id if commit else None}

    def _apply_consolidation(self, changes: Changes, result: dict, pool: dict[str, Memory], space: str, actor: str,
                             episodes: dict[str, Episode] | None = None) -> None:
        episodes = episodes or {}
        def get(memory_id: Any) -> Memory | None:
            if not isinstance(memory_id, str) or memory_id not in pool:
                return None
            return changes.items[memory_id][0] if memory_id in changes.items else pool[memory_id]

        for merge in result.get("merges") or []:
            if not isinstance(merge, dict):
                continue
            keep = get(merge.get("keep_id"))
            duplicates = [m for d in merge.get("duplicate_ids") or [] if (m := get(d)) is not None and m.id != getattr(keep, "id", None)]
            if keep is None or keep.status not in RECALLABLE or not duplicates:
                continue
            kept = keep.model_copy(deep=True)
            if _norm(str(merge.get("content") or "")):
                kept.content = _norm(str(merge["content"]))
            for duplicate in duplicates:
                self._merge_evidence(kept, duplicate.evidence, duplicate.keywords)
                kept.derived_from = list(dict.fromkeys([*kept.derived_from, *duplicate.derived_from]))
                kept.entities = list(dict.fromkeys([*kept.entities, *duplicate.entities]))
                kept.relations.append(Relation(type="supersedes", target_id=duplicate.id, note="merge"))
                merged = duplicate.model_copy(deep=True)
                merged.status, merged.status_reason = MemoryStatus.superseded, f"合并到 {kept.id}"
                changes.put(merged, "superseded")
            changes.put(kept, "merge")

        for insight in result.get("insights") or []:
            if not isinstance(insight, dict):
                continue
            derived = insight.get("derived_from") or []
            sources = [m for i in derived if (m := get(i)) is not None and m.status in RECALLABLE]
            processes = [episodes[i] for i in derived if isinstance(i, str) and i in episodes]
            content = _norm(str(insight.get("content") or ""))
            # Several memories, or one finished process, can teach something.
            if len(sources) + 2 * len(processes) < 2 or not content:
                continue
            memory_type = str(insight.get("type") or "insight").lower()
            memory_type = memory_type if memory_type in MEMORY_TYPES else "insight"
            level = 1 + max([max(s.level, 1 if s.layer == "core" else 0) for s in sources] or [0])
            memory = Memory(
                id=memory_id_for(space, content), type=memory_type, content=content, space=space, layer="core", level=level,
                project_id=sources[0].project_id if sources else processes[0].project_id,
                epistemic=Epistemic.inferred, confidence=self._confidence(insight),
                conditions=_norm(str(insight.get("conditions") or ""))[:300],
                derived_from=[s.id for s in sources] + [p.id for p in processes],
                entities=list(dict.fromkeys([*(e for s in sources for e in s.entities), *(e for p in processes for e in p.entities)])),
                evidence=[Evidence(event_id=s.id, role="memory", quote=truncate(s.content, 200)) for s in sources[:6]]
                + [Evidence(event_id=p.id, role="memory", quote=truncate(f"{p.title}：{p.outcome}", 200)) for p in processes[:3]],
                keywords=[str(k)[:40] for k in insight.get("keywords") or [] if k][:12] if isinstance(insight.get("keywords"), list) else [],
                source_agent=actor, sync_remote=all(s.sync_remote for s in [*sources, *processes]),
                embedding_policy=("remote" if any(getattr(s, "embedding_policy", "inherit") == "remote"
                                                  for s in [*sources, *processes])
                                  else "local" if not all(s.sync_remote for s in [*sources, *processes]) else "inherit"),
            )
            if changes.current(memory.id) is None:
                changes.put(memory, "insight")

        for expire in result.get("expire") or []:
            memory = get(expire.get("id")) if isinstance(expire, dict) else None
            valid_to = expire.get("valid_to") if isinstance(expire, dict) else None
            if memory is not None and isinstance(valid_to, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", valid_to):
                updated = memory.model_copy(deep=True)
                updated.valid_to = valid_to
                changes.put(updated, "expire")

        for dispute in result.get("disputes") or []:
            members = [m for i in (dispute.get("ids") or [] if isinstance(dispute, dict) else []) if (m := get(i)) is not None]
            if len(members) < 2:
                continue
            for memory in members:
                if memory.status == MemoryStatus.active:
                    updated = memory.model_copy(deep=True)
                    updated.status, updated.status_reason = MemoryStatus.disputed, truncate(str(dispute.get("reason") or "整理时发现矛盾"), 200)
                    changes.put(updated, "dispute")

        for review in result.get("reviews") or []:
            memory = get(review.get("id")) if isinstance(review, dict) else None
            if memory is None or memory.status != MemoryStatus.review:
                continue
            updated = memory.model_copy(deep=True)
            if review.get("decision") == "deprecate":
                updated.status, updated.status_reason = MemoryStatus.deprecated, truncate(str(review.get("reason") or "复核后弃用"), 200)
                changes.put(updated, "deprecate")
                self._cascade(changes, [updated.id])
            else:
                updated.status, updated.status_reason = MemoryStatus.active, truncate(str(review.get("reason") or "复核后保留"), 200)
                changes.put(updated, "keep")
    async def nightly_understanding(self, actor: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        """The night settles or cancels today's drafts based on model understanding and broader context."""
        actor = actor or self.system_author
        if not self.drafting():
            return {"status": "skipped", "reason": "drafts_off"}
        if not self.gateway.configured("night"):
            return {"status": "skipped", "reason": "no_model"}
        pending = self.drafts.pending(kind="memory")
        if not pending:
            return {"status": "ok", "settled": 0, "cancelled": 0, "spaces": []}
        by_space: dict[str, list[Draft]] = {}
        for draft in pending:
            by_space.setdefault(draft.space, []).append(draft)
        counts = {"settled": 0, "cancelled": 0}
        spaces_done = []
        night_id = stable_id("night", datetime.now().date().isoformat())
        for space, drafts in by_space.items():
            project = self.repository.get_project(space.removeprefix("project/")) if space.startswith("project/") else None
            memories = {m.id: m for m in self.repository.list_memories() if m.space == space and m.status in RECALLABLE}
            for draft in drafts:
                if draft.target_id and draft.target_id.startswith("mem_"):
                    memories.setdefault(draft.target_id, self.repository.get_memory(draft.target_id))
            payload = {
                "NOW": datetime.now().astimezone().isoformat(timespec="minutes"),
                "PROJECT": project.name if project else "",
                "DRAFTS": [
                    {"id": d.id, "op": d.op, "type": d.payload.get("type"), "content": d.payload.get("content"),
                     "conditions": d.payload.get("conditions", ""), "target": d.target_id,
                     "from": d.payload.get("kind") or "extract", "reason": d.reason,
                     "evidence_count": len(d.payload.get("evidence") or [])}
                    for d in drafts[:60]
                ],
                "KNOWN_MEMORIES": [
                    {"id": m.id, "type": m.type, "content": m.content, "conditions": m.conditions,
                     "status": m.status.value, "updated": m.updated_at.date().isoformat()}
                    for m in list(memories.values())[:80]
                ],
            }
            result = await self.gateway.generate_json("night", load_prompt("night", self.home), payload)
            if not isinstance(result, dict) or not isinstance(result.get("decisions"), list):
                continue
            settled, cancelled = [], []
            for decision in result["decisions"]:
                if not isinstance(decision, dict) or decision.get("id") not in {d.id for d in drafts}:
                    continue
                if decision.get("decision") == "settle":
                    settled.append(decision["id"])
                elif decision.get("decision") == "cancel":
                    cancelled.append((decision["id"], decision.get("reason", "夜间理解取消")))
            if dry_run:
                counts["settled"] += len(settled)
                counts["cancelled"] += len(cancelled)
                spaces_done.append(space)
                continue
            settled_drafts = [d for d in drafts if d.id in settled]
            self._commit_drafts(settled_drafts, night_id, actor)
            cancelled_ids = [draft_id for draft_id, _ in cancelled]
            self.drafts.settle(cancelled_ids, CANCELLED)
            counts["settled"] += len(settled)
            counts["cancelled"] += len(cancelled)
            spaces_done.append(space)
        self.runtime.set_config("last_night_at", iso_now())
        self.runtime.audit("night.understanding", {"night_id": night_id, **counts, "spaces": spaces_done})
        return {"status": "ok", **counts, "spaces": spaces_done, "night_id": night_id}

    def _commit_drafts(self, drafts: list[Draft], night_id: str, actor: str) -> CognitiveCommit | None:
        """Turn settled drafts into a cognitive commit, then mark them settled in drafts.db."""
        if not drafts:
            return None
        changes = Changes(self.repository)
        for draft in drafts:
            if draft.kind != "memory" or draft.payload.get("id") is None:
                continue
            memory = Memory.model_validate(draft.payload)
            current = self.repository.get_memory(memory.id)
            if current is not None and draft.base_revision is not None and current.revision != draft.base_revision:
                # Someone else changed it since this draft was made; skip to avoid conflict.
                continue
            changes.put(memory, draft.op)
        if not changes:
            return None
        commit, _ = self._commit(changes, kind="night", actor=actor,
                                 event_refs=list(dict.fromkeys(ref for d in drafts for ref in d.event_refs)),
                                 commit_id=night_id, reason=f"夜间确认 {datetime.now().date().isoformat()}")
        turn_keys = list(dict.fromkeys(ref for d in drafts for ref in d.event_refs))
        self.drafts.settle([d.id for d in drafts], night_id, turn_keys)
        return commit


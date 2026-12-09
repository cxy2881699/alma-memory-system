from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EmbeddingPolicy = Literal["inherit", "local", "remote", "skip"]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utcnow().isoformat()


def stable_id(prefix: str, *parts: str, length: int = 20) -> str:
    payload = "\x1f".join(parts).encode("utf-8")
    return f"{prefix}_{hashlib.sha256(payload).hexdigest()[:length]}"


def content_hash(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class MemoryStatus(str, Enum):
    active = "active"
    disputed = "disputed"
    # A source was deprecated; the next consolidation decides whether it still holds.
    review = "review"
    superseded = "superseded"
    deprecated = "deprecated"


RECALLABLE = (MemoryStatus.active, MemoryStatus.disputed, MemoryStatus.review)


class Epistemic(str, Enum):
    explicit = "explicit"
    observed = "observed"
    inferred = "inferred"


class Claim(str, Enum):
    """Who a memory is about, so an Agent's own operation is never rewritten as user behavior."""

    user_instruction = "user_instruction"  # the user asked for something to be done
    user_fact = "user_fact"                # the user stated a fact, experience, or preference
    agent_action = "agent_action"          # the Agent itself performed an operation
    agent_observation = "agent_observation"  # the Agent observed the memory system, a tool or a search result


# Records about the Agent itself: never inferred, never consolidated into user insights.
AGENT_CLAIMS = frozenset({Claim.agent_action, Claim.agent_observation})
# Meta-observations ("searched X, 0 hits") stay in the activity log; concrete Agent deliverables and pitfalls remain recallable.
NOT_RECALLED_CLAIMS = frozenset({Claim.agent_observation})


class Evidence(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # A raw turn id, or a memory id when role == "memory" (consolidated knowledge).
    event_id: str
    revision: int = 1
    role: Literal["user", "assistant", "tool", "memory"] = "user"
    quote: str


class Relation(BaseModel):
    type: Literal["derived_from", "supports", "contradicts", "supersedes", "refines", "related_to"]
    target_id: str
    note: str = ""


class SourceEvent(BaseModel):
    """One captured conversation turn. Never rewritten; a changed turn becomes a new revision."""

    model_config = ConfigDict(extra="ignore")

    event_id: str
    revision: int = Field(default=1, ge=1)
    agent_id: str
    session_id: str
    native_event_id: str = ""
    turn_index: int = 0
    space: str = "user/shared"
    device_id: str = ""
    project_id: str = ""
    cwd: str = ""
    # local_only: kept on this device, never pushed or sent to a remote model.
    privacy_mode: Literal["normal", "local_only", "incognito"] = "normal"
    # inherit: follow the configured embedding provider. local/remote/skip override it for this
    # turn so a private folder can keep semantic recall without sending text to a remote service.
    embedding_policy: EmbeddingPolicy = "inherit"
    occurred_at: datetime
    received_at: datetime = Field(default_factory=utcnow)
    user_text: str = ""
    assistant_text: str = ""
    tools: list[dict[str, Any]] = Field(default_factory=list)
    kind: Literal["conversation", "explicit"] = "conversation"
    content_hash: str = ""

    @property
    def key(self) -> str:
        return f"{self.event_id}@{self.revision}"

    def canonical_content(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "session_id": self.session_id,
            "native_event_id": self.native_event_id,
            "turn_index": self.turn_index,
            "space": self.space,
            "project_id": self.project_id,
            "privacy_mode": self.privacy_mode,
            "user_text": self.user_text,
            "assistant_text": self.assistant_text,
            "tools": self.tools,
            "kind": self.kind,
        }

    def with_hash(self) -> "SourceEvent":
        self.content_hash = content_hash(self.canonical_content())
        return self


class Memory(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    # decision | convention | preference | fact | experience | event | todo | insight
    type: str = "fact"
    content: str
    space: str = "user/shared"
    project_id: str = ""
    status: MemoryStatus = MemoryStatus.active
    status_reason: str = ""
    # "memory" comes from one conversation; "core" is consolidated from several memories.
    layer: Literal["memory", "core"] = "memory"
    # Consolidation depth: 0 for memories, 1 for insights from memories, 2 for insights from insights, ...
    level: int = Field(default=0, ge=0)
    epistemic: Epistemic = Epistemic.explicit
    # Older memories predate this field and are treated as user facts.
    claim: Claim = Claim.user_fact
    confidence: float = Field(default=0.9, ge=0, le=1)
    conditions: str = ""
    valid_to: str | None = None
    is_temporary: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    revision: int = Field(default=1, ge=1)
    evidence: list[Evidence] = Field(default_factory=list)
    relations: list[Relation] = Field(default_factory=list)
    derived_from: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    # Entity ids this memory is about (graph ABOUT edges).
    entities: list[str] = Field(default_factory=list)
    # Write-time understanding. inference: what follows from the content that the user did not say.
    inference: str = ""
    # When this memory is needed ("问某种药能不能吃时"); embedded on its own, never in the lexical index.
    applies_when: str = ""
    domain: str = ""
    # From the most specific to the broadest: ["青霉素类", "抗生素", "药物"].
    categories: list[str] = Field(default_factory=list)
    # Typical members of categories[0] ("阿莫西林"), guessed by the model: graph edges only, never words.
    category_members: list[str] = Field(default_factory=list)
    source_agent: str
    policy_version: str = "extract-v2"
    model_version: str = ""
    sync_remote: bool = True
    embedding_policy: EmbeddingPolicy = "inherit"

    def searchable_text(self) -> str:
        text = " ".join([self.content, self.conditions, " ".join(self.keywords)])
        # Appended only when present: a memory without them keeps its old text, so its cached vector stays valid.
        understood = " ".join(filter(None, [self.inference, " ".join(self.categories)]))
        return f"{text} {understood}" if understood else text

    def taxonomy_edges(self) -> list[tuple[str, str]]:
        """(narrower, broader) pairs: each category in the chain, and each member of the most specific one."""
        chain = list(zip(self.categories, self.categories[1:]))
        members = [(m, self.categories[0]) for m in self.category_members] if self.categories else []
        return list(dict.fromkeys(chain + members))

    def event_ids(self) -> set[str]:
        return {e.event_id for e in self.evidence if e.role != "memory"}


ENTITY_TYPES = ("person", "project", "component", "tool", "organization", "concept", "place", "other")


class Entity(BaseModel):
    """A stable thing memories are about: a person, project, module, tool, ..."""

    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    type: str = "other"
    aliases: list[str] = Field(default_factory=list)
    space: str = "user/shared"
    description: str = ""
    sync_remote: bool = True
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    def names(self) -> list[str]:
        return [self.name, *self.aliases]


STEP_KINDS = ("goal", "attempt", "obstacle", "decision", "result", "note")
EPISODE_STATUSES = ("ongoing", "succeeded", "failed", "abandoned", "deprecated")


class EpisodeStep(BaseModel):
    order: int
    kind: str = "note"
    text: str
    event_id: str
    revision: int = 1
    quote: str = ""
    agent_id: str = ""
    at: datetime = Field(default_factory=utcnow)


class Episode(BaseModel):
    """A process over several turns: a goal, ordered steps backed by verbatim quotes, and an outcome."""

    model_config = ConfigDict(extra="ignore")

    id: str
    title: str
    goal: str = ""
    status: str = "ongoing"
    outcome: str = ""
    space: str = "user/shared"
    project_id: str = ""
    steps: list[EpisodeStep] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    memory_ids: list[str] = Field(default_factory=list)
    # The episode that came before this one in the same space: a timeline of processes.
    follows: str = ""
    source_agent: str
    sync_remote: bool = True
    started_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    def searchable_text(self) -> str:
        return " ".join([self.title, self.goal, self.outcome, *(s.text for s in self.steps)])

    def recall_text(self, window: int = 4) -> str:
        """Bounded view matched at recall time: matches what `episode_line` actually shows."""
        recent = self.steps[-window:] if window > 0 else self.steps
        return " ".join(filter(None, [self.title, self.goal, self.outcome, *(s.text for s in recent)]))

    def event_ids(self) -> set[str]:
        return {s.event_id for s in self.steps}


class EntityRelation(BaseModel):
    """subject —predicate→ object between two entities, valid over a period of time."""

    model_config = ConfigDict(extra="ignore")

    id: str
    subject: str
    predicate: str
    object: str
    space: str = "user/shared"
    status: Literal["active", "ended", "deprecated"] = "active"
    valid_from: str = ""
    valid_to: str = ""
    evidence: list[Evidence] = Field(default_factory=list)
    source_agent: str
    sync_remote: bool = True
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class MemoryRevision(BaseModel):
    id: str
    memory_id: str
    revision: int
    base_revision: int | None = None
    reason: str
    memory: Memory
    created_at: datetime = Field(default_factory=utcnow)
    actor: str
    policy_version: str = "extract-v2"


class CognitiveCommit(BaseModel):
    id: str
    kind: Literal["extract", "explicit", "consolidate", "revise", "night"] = "extract"
    event_refs: list[str] = Field(default_factory=list)
    memory_ids: list[str] = Field(default_factory=list)
    revision_ids: list[str] = Field(default_factory=list)
    episode_ids: list[str] = Field(default_factory=list)
    relation_ids: list[str] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utcnow)
    actor: str = ""
    policy_version: str = "extract-v2"
    model_version: str = ""
    repository_head: str = ""
    sync_remote: bool = True


class ProjectProfile(BaseModel):
    project_id: str
    name: str
    space: str
    remotes: list[str] = Field(default_factory=list)
    # device_id -> local folders that belong to this project
    aliases: dict[str, list[str]] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utcnow)


class AgentProfile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # "<agent_name>@<device_name>", e.g. "claude-code@macmini"
    agent_id: str
    name: str
    kind: str = "generic"
    device_id: str = ""
    device_name: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    disabled: bool = False


class EventReceipt(BaseModel):
    event_id: str
    revision: int
    status: Literal["accepted", "duplicate", "conflict", "rejected"]
    detail: str = ""

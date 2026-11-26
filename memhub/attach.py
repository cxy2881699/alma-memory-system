"""One attached line under a top recalled memory: what it was earlier, or the process it came from.

Papers on memory recall find the biggest single gain in bringing back a hit's surrounding episode, and
also that more context past a few items hurts. So only the first few memories get one short line each,
inside the same character budget, and the line is dropped before any memory is.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .models import Episode, Memory, MemoryRevision, SourceEvent
from .recall import EPISODE_TAGS, _mmdd
from .text import truncate

# Settled conclusions do not need their story; the line would only cost characters.
NO_CONTEXT_TYPES = frozenset({"preference", "convention"})
# Types where "it used to be X" changes how the current statement should be read.
HISTORY_TYPES = frozenset({"decision", "convention", "preference", "fact"})
HISTORY_CHARS = 80
RAW_CHARS = 120


@dataclass(frozen=True)
class AttachPolicy:
    items: int = 2
    chars: int = 200

    @classmethod
    def from_settings(cls, rs: dict[str, Any]) -> "AttachPolicy | None":
        return cls(int(rs["context_items"]), int(rs["context_chars"])) if rs["attach_enabled"] else None


def history_line(memory: Memory, revisions: list[MemoryRevision], historical: bool) -> str:
    """"此前：…" when the memory replaced an older one or its own wording changed."""
    if not (historical or memory.type in HISTORY_TYPES):
        return ""
    current = memory.content.strip()
    older = [r for r in revisions if r.revision < memory.revision and r.memory.content.strip() != current]
    if not older:
        return ""
    previous = older[-1]
    return f"  · 此前：{truncate(previous.memory.content, HISTORY_CHARS)}（{_mmdd(previous.created_at)}，已更新）"


def superseded_line(memory: Memory, get_memory: Callable[[str], Memory | None]) -> str:
    for relation in memory.relations:
        if relation.type == "supersedes" and (old := get_memory(relation.target_id)) is not None:
            return f"  · 此前：{truncate(old.content, HISTORY_CHARS)}（{_mmdd(old.updated_at)}，已被取代）"
    return ""


def episode_attachment(episode: Episode, limit: int) -> str:
    steps = "；".join(s.text for s in episode.steps[-2:])
    outcome = f"；结果：{episode.outcome}" if episode.outcome else ""
    status = EPISODE_TAGS.get(episode.status, episode.status)
    return "  · " + truncate(f"所属过程（{status}）：{episode.title}：{steps}{outcome}", limit)


def raw_attachment(event: SourceEvent, limit: int) -> str:
    return "  · " + truncate(f"原话 {_mmdd(event.occurred_at)}：{event.user_text.strip()}", limit)

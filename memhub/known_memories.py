"""Which existing memories the extraction model sees, so it updates or supersedes instead of duplicating.

Not a fixed top-k: every memory with a strong tie to the turn (the recall gate), the ones the Agent was
just shown, and the ones the graph connects to the turn's entities, categories and open episodes, cut to
a character budget. Order is priority: what was just shown, then search hits, then graph neighbours, so
the budget drops the weakest graph neighbours first.
"""
from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Callable

from .models import RECALLABLE, Claim, Episode, Memory
from .recall import Gate, Recaller
from .understood_routes import category_hits, mentioned

if TYPE_CHECKING:
    from .drafts import DraftStore
    from .index import LocalIndex

SEARCH_LIMIT = 200
GRAPH_LIMIT = 30
EPISODE_MEMORIES = 10
# Without the gate (word rarity off) nothing says which candidates are strong; keep the old fixed count.
UNGATED_K = 12
SKIP = frozenset({Claim.agent_action})


def entry(memory: Memory, via: str) -> dict[str, Any]:
    item = {"id": memory.id, "type": memory.type, "content": memory.content, "conditions": memory.conditions,
            "status": memory.status.value, "via": via}
    if via == "just_shown":
        item["just_shown"] = True
    if via == "draft":
        item["stage"] = "draft"
    return item


def with_drafts(chosen: dict[str, tuple[Memory, str]], drafts: DraftStore, query: str, spaces: list[str],
                limit: int) -> dict[str, tuple[Memory, str]]:
    """Add today's drafts the turn's words touch, so a later turn updates them instead of repeating them."""
    out = dict(chosen)
    for draft, _ in drafts.search(query, spaces, limit * 2):
        memory = draft.memory
        if memory is None or memory.id in out or memory.claim in SKIP or memory.status not in RECALLABLE:
            continue
        out[memory.id] = (memory, "draft")
        if sum(1 for _, via in out.values() if via == "draft") >= limit:
            break
    return out


def select(recaller: Recaller, index: LocalIndex, query: str, spaces: list[str], gate: Gate, vector,
           linked: list[str], shown: dict[str, Memory], episodes: list[Episode], get_memory: Callable[[str], Memory | None],
           budget: int) -> dict[str, tuple[Memory, str]]:
    """memory id -> (memory, why it is shown), in priority order, within `budget` characters of entries."""
    statuses = [s.value for s in RECALLABLE]
    chosen: dict[str, tuple[Memory, str]] = {m.id: (m, "just_shown") for m in shown.values()}

    def offer(memory: Memory, via: str) -> None:
        if memory.id not in chosen and memory.claim not in SKIP and memory.space in spaces:
            chosen[memory.id] = (memory, via)

    if gate.enabled:
        hits = recaller.search(query, spaces, limit=SEARCH_LIMIT, vector=vector, gate=gate, skip_claims=SKIP)
    else:
        hits = recaller.search(query, spaces, limit=UNGATED_K, vector=vector, skip_claims=SKIP)
    for hit in hits:
        offer(hit.memory, "search")
    specific = sorted(recaller.specific_entities(linked, gate)) if gate.rarity else sorted(linked)
    for row in index.memories_about(specific, spaces, statuses, limit=GRAPH_LIMIT):
        if row["entities"]:
            offer(row["memory"], "entity")
    counts = index.categories_in(spaces, statuses)
    names = mentioned(query, counts.keys() | index.taxonomy_names(spaces))
    if names:
        rows = index.memories_in_categories(names, spaces, statuses, limit=GRAPH_LIMIT)
        for hit in category_hits(rows, names, counts):
            if hit.strong:
                offer(hit.memory, "category")
    for episode in episodes:
        for memory_id in episode.memory_ids[-EPISODE_MEMORIES:]:
            memory = get_memory(memory_id)
            if memory is not None and memory.status in RECALLABLE:
                offer(memory, "episode")
    kept: dict[str, tuple[Memory, str]] = {}
    used = 0
    for memory_id, (memory, via) in chosen.items():
        cost = len(json.dumps(entry(memory, via), ensure_ascii=False))
        if kept and used + cost > budget and via != "just_shown":
            continue
        kept[memory_id] = (memory, via)
        used += cost
    return kept

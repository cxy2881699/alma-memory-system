"""Give memories written before write-time understanding their inference, scene, domain and categories.

One model call reads a batch of memories and proposes understanding for each; the content is never
touched. A memory counts as understood once it has a domain, so a batch that fails is simply retried
on the next run, and a memory the model could not place is filed under "其他" instead of being asked again.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .cognitive import Changes
from .model_gateway import load_prompt
from .models import NOT_RECALLED_CLAIMS, RECALLABLE, Memory
from .understanding import parse

if TYPE_CHECKING:
    from .hub import MemoryHub

BATCH_SIZE = 10
KNOWN_CATEGORIES_LIMIT = 80
REASON = "补做理解"


def pending(hub: MemoryHub) -> list[Memory]:
    """Recallable memories about the user that have no understanding yet, by space and then oldest first."""
    local_model = hub.cognition._model_is_local("extract")
    memories = [
        m for m in hub.repository.list_memories()
        if m.status in RECALLABLE and m.claim not in NOT_RECALLED_CLAIMS and not m.domain
        # Private memories only go to a model on this machine, as in extraction.
        and (m.sync_remote or local_model)
    ]
    # Grouped by space so a batch only sees the category names of the spaces it belongs to.
    return sorted(memories, key=lambda m: (m.space, m.created_at, m.id))


def _known_categories(hub: MemoryHub, spaces: list[str]) -> list[str]:
    """The most used category names in these spaces, as extraction shows them for its own space."""
    counts = hub.index.categories_in(spaces, [s.value for s in RECALLABLE])
    return sorted(counts, key=lambda name: (-counts[name], name))[:KNOWN_CATEGORIES_LIMIT]


def _proposals(result: Any) -> dict[str, dict[str, Any]]:
    items = result.get("items") if isinstance(result, dict) else None
    if not isinstance(items, list):
        return {}
    return {item["id"]: item for item in items if isinstance(item, dict) and isinstance(item.get("id"), str)}


def _apply(hub: MemoryHub, batch: list[Memory], proposals: dict[str, dict[str, Any]]) -> int:
    """Commit the understanding of one batch; memories changed since they were read are left for the next run."""
    with hub.repository.transaction():
        changes = Changes(hub.repository)
        for sent in batch:
            proposal = proposals.get(sent.id)
            current = hub.repository.get_memory(sent.id)
            if proposal is None or current is None or current.revision != sent.revision or current.domain:
                continue
            understood = parse(proposal)
            understood["domain"] = understood.get("domain") or "其他"
            changes.put(current.model_copy(update=understood), "revise")
        if not changes:
            return 0
        hub.cognition._commit(changes, kind="revise", actor=hub.cognition.system_author, reason=REASON,
                              model_version=hub.gateway.active_model_version("extract"), touch=False)
        return len(changes.items)


async def understand_existing(hub: MemoryHub, limit: int | None = None, batch_size: int = BATCH_SIZE) -> dict[str, Any]:
    """Fill in understanding for up to `limit` memories; returns how many were done and how many remain."""
    if not hub.gateway.configured("extract"):
        return {"status": "skipped", "reason": "no_model"}
    todo = pending(hub)[:limit] if limit else pending(hub)
    prompt = load_prompt("understand", hub.home)
    done, failed = 0, []
    for start in range(0, len(todo), batch_size):
        batch = todo[start:start + batch_size]
        payload = {
            "MEMORIES": [{"id": m.id, "type": m.type, "content": m.content, "conditions": m.conditions} for m in batch],
            "KNOWN_CATEGORIES": _known_categories(hub, sorted({m.space for m in batch})),
        }
        try:
            result = await hub.gateway.generate_json("extract", prompt, payload)
        except Exception as exc:  # one bad batch must not stop the rest; it stays pending
            failed.append({"ids": [m.id for m in batch], "error": f"{type(exc).__name__}: {exc}"[:300]})
            continue
        done += _apply(hub, batch, _proposals(result))
    return {"status": "ok", "understood": done, "failed_batches": failed, "remaining": len(pending(hub))}

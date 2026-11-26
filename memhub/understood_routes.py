"""Recall routes built on write-time understanding: categories, scenes and error signatures.

Each turns a question into candidates with a score in 0..1 and says whether the match is strong enough
to vouch for injection on its own; Recaller.search fuses them with the word, vector and entity routes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from .entities import STOP_NAMES, _bounded, normalize
from .models import Memory

# A memory filed directly under a category the question names vouches only when the category is this narrow:
# "青霉素类" holds a few memories, "开发工具" holds every note about any tool.
NARROW_CATEGORY_MEMORIES = 5
# Error codes, exception classes and HTTP statuses: "又报 ECONNRESET 了" should find last time's fix.
_ERROR_PATTERNS = (
    re.compile(r"\bE[A-Z]{3,}\b"),
    re.compile(r"\bERR_[A-Z0-9_]{3,}\b"),
    re.compile(r"\b[A-Z][A-Za-z0-9]*(?:Error|Exception)\b"),
    re.compile(r"(?i)\b(?:http|status(?: code)?)\s*[:=]?\s*[45]\d{2}\b"),
)
_GENERIC_ERRORS = frozenset({"eof", "exception", "error"})


@dataclass(frozen=True)
class RouteHit:
    memory: Memory
    score: float
    strong: bool


def error_signatures(text: str) -> list[str]:
    """Exact error identifiers in the text, lower-cased, first seen first."""
    found: dict[str, None] = {}
    for pattern in _ERROR_PATTERNS:
        for match in pattern.finditer(text or ""):
            signature = re.sub(r"\s+", " ", match.group(0)).casefold()
            if signature not in _GENERIC_ERRORS:
                found[signature] = None
    return list(found)


def signature_hits(signatures: list[str], memories: Iterable[Memory]) -> list[RouteHit]:
    """Memories that contain one of the signatures verbatim."""
    if not signatures:
        return []
    hits = []
    for memory in memories:
        text = memory.searchable_text().casefold()
        if any(s in text for s in signatures):
            hits.append(RouteHit(memory, 0.9, True))
    return hits


def mentioned(text: str, names: Iterable[str]) -> list[str]:
    """Category names that occur in the text; longer names win overlapping spans, Latin names are whole words."""
    low = (text or "").casefold()
    taken: list[tuple[int, int]] = []
    found: dict[str, None] = {}
    for name in sorted({normalize(n) for n in names}, key=lambda n: (-len(n), n)):
        if len(name) < 2 or name in STOP_NAMES:
            continue
        start = low.find(name)
        while start >= 0:
            end = start + len(name)
            if (not name.isascii() or _bounded(low, start, end)) and not any(s < end and start < e for s, e in taken):
                taken.append((start, end))
                found[name] = None
                break
            start = low.find(name, start + 1)
    return list(found)


def category_hits(rows: list[dict[str, Any]], names: list[str], counts: dict[str, int]) -> list[RouteHit]:
    """Score memories_in_categories rows; only a narrow category the question reaches directly vouches.

    Walking up the tree finds what shares a broad category with the question ("blender" → 开发工具 → a note
    about printing PDFs), so those rows only strengthen other routes. A memory vouches when its most specific
    category is narrow and the question names it, or names a member the memory listed for it
    (阿莫西林 for 对青霉素过敏). A member of a broad category ("alma" under 记忆系统) is just a word match."""
    asked = {normalize(n) for n in names}
    hits = []
    for row in rows:
        memory = row["memory"]
        own = normalize(memory.categories[0]) if memory.categories else ""
        narrow = bool(own) and counts.get(own, 0) <= NARROW_CATEGORY_MEMORIES
        named = own in asked or bool(asked & {normalize(m) for m in memory.category_members})
        distance = row["hops"] + row["rank"]
        hits.append(RouteHit(memory, max(0.3, 0.8 - 0.15 * distance), narrow and named))
    return hits


def scene_bar(similarities: list[float], min_cosine: float, margin: float, min_docs: int, enabled: bool) -> float:
    """The cosine a scene must reach: a floor, and with enough scenes, clear of how close scenes sit in general."""
    if not enabled or margin <= 0 or len(similarities) < min_docs:
        return min_cosine
    ranked = sorted(similarities, reverse=True)
    return max(min_cosine, ranked[len(ranked) // 10] + margin)

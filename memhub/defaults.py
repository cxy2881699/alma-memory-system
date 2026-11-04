"""Out-of-the-box settings. Users override any key with `mem config set` or the web UI."""
from __future__ import annotations

import copy
from typing import Any

HUB_PORT = 8787
HUB_URL = f"http://127.0.0.1:{HUB_PORT}"

DEFAULTS: dict[str, Any] = {
    "recall": {
        # Per-turn injection: at most this many items and characters.
        "max_items": 8,
        "max_chars": 2400,
        # Lexical relevance (0..1) an item needs before it is injected.
        "min_relevance": 0.18,
        # The same memory is not injected twice into one session within this window.
        "dedup_hours": 24,
        "raw_items": 2,
        "deep_max_chars": 6000,
        "deep_triggers": [
            "原文", "原话", "当时", "详细回忆", "深度回忆", "查一下记忆", "之前的代码", "之前怎么",
            "上次怎么", "原始记录", "deep recall", "original text", "what exactly did",
        ],
    },
    "embedding": {
        # Vector recall is used only when an embedding model is configured.
        "dimensions": 1024,
        # How long a per-turn recall waits for the query vector; slower results arrive at the next tool call.
        "wait_seconds": 1.2,
        # Cosine similarity mapped to relevance: below min is ignored, full counts as a perfect match.
        "min_similarity": 0.40,
        "full_similarity": 0.65,
        "backfill_batch": 16,
    },
    "extract": {
        # Related memories shown to the model so it can update instead of duplicating.
        "top_k": 12,
        "max_turn_chars": 12000,
    },
    "consolidate": {
        # Local hour of the daily "sleep" pass; push follows it.
        "hour": 3,
        "max_memories": 60,
        "related_k": 5,
    },
    "sync": {
        "pull_hours": 4,
        "push_daily": True,
    },
    "capture": {
        # Turns older than this are not back-filled when an agent is first connected.
        "backfill_days": 0,
        "scan_days": 7,
        "idle_complete_seconds": 180,
    },
}


def merged(overrides: dict[str, Any] | None) -> dict[str, Any]:
    result = copy.deepcopy(DEFAULTS)
    for section, values in (overrides or {}).items():
        if isinstance(values, dict) and isinstance(result.get(section), dict):
            result[section].update(values)
        else:
            result[section] = values
    return result

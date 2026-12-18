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
        # The same memory is not injected twice into one session within this window (or turn span).
        "dedup_hours": 24,
        "dedup_turns": 8,
        "raw_items": 2,
        "deep_max_chars": 6000,
        "deep_triggers": [
            "原文", "原话", "当时", "详细回忆", "深度回忆", "查一下记忆", "之前的代码", "之前怎么",
            "上次怎么", "原始记录", "deep recall", "original text", "what exactly did",
        ],
        # Query rewriting: used when the rule gate matches and a rewrite_expand model is configured.
        "rewrite_enabled": True,
        # Seconds from the start of the hook: the rewrite chain is waited for this long; a later result
        # is injected at the next tool call instead.
        "rewrite_wait_s": 1.5,
        # Seconds from the start of the hook: rewritten queries not embedded by then search without vectors.
        # The hook client gives up at 2.3 s, so this leaves room for the searches and the response.
        "rewrite_embed_deadline_s": 1.7,
        # A rewrite finishing later than this is dropped instead of being injected into a later turn.
        "rewrite_late_window_s": 10.0,
        # Embedding timeout for rewritten queries on the late path.
        "late_embed_timeout_s": 3.0,
        "rrf_k": 60,
        # Word rarity: words in more than this share of memories and user turns carry no meaning for recall.
        # Below `idf_min_docs` documents the counts are too thin to call any word common.
        "idf_enabled": True,
        "idf_common_df_ratio": 0.15,
        "idf_min_docs": 50,
        # Inject a memory only when a strong signal ties it to the question: enough of the question's rare
        # words, a close embedding, a named entity, or the period a recap asks about. None at all: inject nothing.
        "gate_enabled": True,
        "gate_min_coverage": 0.20,
        "gate_min_cosine": 0.45,
        # ...and at least this much above the library's 90th-percentile similarity to the question.
        "gate_cosine_margin": 0.08,
        # A marginal lexical-only hit (`coverage < gate_unconfirmed_coverage`) whose cached vector sits below
        # `gate_veto_cosine` is cross-domain homonym noise ("3D 渲染" vs "MIDI 渲染") and is vetoed. 0 disables.
        "gate_veto_cosine": 0.35,
        "gate_unconfirmed_coverage": 0.35,
        # Rank fusion: each route ranks on its own, then weighted RRF blended with relevance orders candidates.
        "rrf_enabled": True,
        "rrf_alpha": 0.6,
        "route_weights": {"lexical": 1.0, "vector": 1.0, "graph": 0.8, "time": 0.8, "rewrite": 0.7,
                          "category": 0.8, "scene": 0.8, "signature": 1.0},
        # Routes over write-time understanding: the categories a question names (阿莫西林 → 青霉素类),
        # the scene a memory is needed in (applies_when, embedded on its own) and exact error codes.
        "understood_routes_enabled": True,
        # A scene vouches at this cosine, and with enough scenes also `gate_cosine_margin` above the 90th percentile.
        "scene_min_cosine": 0.50,
        # Within one turn, a memory whose vector is this close to an already chosen one is a repeat.
        "dedup_enabled": True,
        "dedup_cosine": 0.92,
        # One short line under each of the first `context_items` memories: its earlier wording when it
        # changed, else the process (episode) it came from, else the user's original words. Never alone.
        "attach_enabled": True,
        "context_items": 2,
        "context_chars": 200,
        # Look-backs and references also search with this many recent turns of the session (no model call).
        "context_turns": 2,
        "context_chars_per_turn": 600,
    },
    "session_history": {
        # Prompts kept per session, how many are shown to the rewrite model, and how much of each.
        "keep_turns": 5,
        "rewrite_turns": 3,
        "prompt_max_chars": 300,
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
        # Earlier turns of the session shown as context; more when the prompt points further back ("之前、刚才").
        "context_turns": 5,
        "context_turns_backref": 10,
        # Characters for those turns. Their user text is always whole; only assistant middles are cut.
        "context_chars": 16000,
        # Characters for related existing memories (all gated hits, just-shown ones and graph neighbours).
        "known_chars": 12000,
        # Today's drafts shown to extraction next to the formal memories (drafts on only).
        "known_drafts": 8,
        # One request's input. A turn that does not fit is split into segments; nothing of it is dropped.
        "max_input_chars": 120000,
        "min_segment_chars": 8000,
    },
    "drafts": {
        # Daytime extraction and explicit operations wait in drafts.db for the nightly understanding.
        # Off until the nightly pass is on: with no night, drafts would never become memories.
        "enabled": False,
        # Today's drafts injected per turn, after the formal memories.
        "recall_items": 3,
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
        # A tool output longer than this (bytes) is stored compressed under blobs/ instead of inside the turn.
        "tool_blob_bytes": 65536,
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

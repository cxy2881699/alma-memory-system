"""Mixed Chinese/English term extraction shared by indexing, recall and extraction.

Latin text is split into words; CJK runs become overlapping two-character terms, so
"支付用的哪家" still matches a memory about "支付方案" without a segmentation dictionary.
When jieba is installed its search-mode words are added as extra terms.
"""
from __future__ import annotations

import math
import re
from functools import lru_cache

MEMORY_CONTEXT_RE = re.compile(r"<memory_context>.*?</memory_context>\s*", re.S)
_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]+")
_LATIN = re.compile(r"[a-z0-9_]+(?:[.\-][a-z0-9_]+)*")
# Function characters that make a CJK bigram useless as a search term.
_CJK_STOP = set("的了吗呢吧啊呀哦嗯是在和与及或我你他她它们这那么个一也都就还把被给让哪什怎样些")
_LATIN_STOP = {
    "the", "a", "an", "is", "are", "was", "be", "to", "of", "in", "on", "for", "and", "or", "it",
    "this", "that", "with", "as", "at", "by", "we", "i", "you", "my", "me", "do", "does", "what",
    "how", "why", "can", "could", "please", "should", "would", "will", "use", "used", "using",
}


def strip_memory_context(text: str) -> str:
    return MEMORY_CONTEXT_RE.sub("", text or "").strip()


@lru_cache(maxsize=1)
def _jieba():
    try:
        import jieba  # type: ignore

        jieba.setLogLevel(60)
        return jieba
    except Exception:
        return None


def terms(text: str) -> list[str]:
    """Return de-duplicated search terms in first-seen order."""
    text = (text or "").casefold()
    out: dict[str, None] = {}
    seg = _jieba()
    for run in _CJK_RUN.findall(text):
        if len(run) == 1:
            if run not in _CJK_STOP:
                out[run] = None
            continue
        for i in range(len(run) - 1):
            gram = run[i:i + 2]
            if gram[0] not in _CJK_STOP and gram[1] not in _CJK_STOP:
                out[gram] = None
        if seg is not None:
            for word in seg.cut_for_search(run):
                if len(word) > 2:
                    out[word] = None
    for word in _LATIN.findall(text):
        if len(word) >= 2 and word not in _LATIN_STOP:
            out[word] = None
            for part in re.split(r"[.\-]", word):
                if len(part) >= 2 and part not in _LATIN_STOP:
                    out[part] = None
    return list(out)


def relevance(query_terms: set[str], doc_terms: set[str]) -> float:
    """Cosine-like overlap in 0..1 that tolerates long prompts and long memories."""
    if not query_terms or not doc_terms:
        return 0.0
    hits = query_terms & doc_terms
    if not hits:
        return 0.0
    weight = sum(1.5 if t.isascii() and len(t) >= 4 else 1.0 for t in hits)
    return min(1.0, weight / math.sqrt(min(len(query_terms), 20) * min(len(doc_terms), 8)))


def fts_query(query_terms: list[str]) -> str:
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in query_terms[:64])


def truncate(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"

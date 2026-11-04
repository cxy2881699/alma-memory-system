"""Mixed Chinese/English term extraction shared by indexing, recall and extraction.

Latin text is split into words; CJK runs become overlapping two-character terms, so
"支付用的哪家" still matches a memory about "支付方案" without a segmentation dictionary.
When jieba is installed its search-mode words are added as extra terms.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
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


_CN_NUMBERS = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def time_range(text: str, now: datetime | None = None) -> tuple[str, str] | None:
    """The period a question refers to ("昨天", "上周", "最近3天", "last week"), as UTC ISO bounds [start, end)."""
    now = (now or datetime.now()).astimezone()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    folded = (text or "").casefold()
    monday = today - timedelta(days=today.weekday())
    first = today.replace(day=1)
    span: tuple[datetime, datetime] | None = None
    days = re.search(r"(?:最近|过去|近|last|past)\s*([0-9]+|[一两二三四五六七八九十])\s*(?:天|日|days?)", folded)
    if days:
        n = int(days.group(1)) if days.group(1).isdigit() else _CN_NUMBERS[days.group(1)]
        span = (today - timedelta(days=n - 1), now + timedelta(seconds=1))
    elif "前天" in folded:
        span = (today - timedelta(days=2), today - timedelta(days=1))
    elif "昨天" in folded or "yesterday" in folded:
        span = (today - timedelta(days=1), today)
    elif "今天" in folded or "today" in folded:
        span = (today, today + timedelta(days=1))
    elif re.search(r"上周|上个?星期|上个?礼拜|last week", folded):
        span = (monday - timedelta(days=7), monday)
    elif re.search(r"本周|这周|这个?星期|this week", folded):
        span = (monday, monday + timedelta(days=7))
    elif re.search(r"上个?月|last month", folded):
        span = ((first - timedelta(days=1)).replace(day=1), first)
    elif re.search(r"本月|这个?月|this month", folded):
        span = (first, (first + timedelta(days=32)).replace(day=1))
    elif re.search(r"最近|近来|这几天|recently|lately", folded):
        span = (today - timedelta(days=6), now + timedelta(seconds=1))
    if span is None:
        return None
    return span[0].astimezone(timezone.utc).isoformat(), span[1].astimezone(timezone.utc).isoformat()


def truncate(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"

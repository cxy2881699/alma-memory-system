"""Mixed Chinese/English term extraction shared by indexing, recall and extraction.

Latin text is split into words, and identifiers ("v1.2", "hub.py") are kept whole as well as in parts.
CJK runs are segmented by jieba: real words ("阿莫西林", "支付") instead of every overlapping pair
("吃阿", "户对"), which were noise in word rarity. Search mode also yields a long word's parts, so
"记忆系统" still meets "记忆". Names the library knows (entities, categories) are added to the
dictionary so they come out whole.
"""
from __future__ import annotations

import math
import re
import threading
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from functools import lru_cache

MEMORY_CONTEXT_RE = re.compile(r"<memory_context>.*?</memory_context>\s*", re.S)
SYSTEM_NOISE_RE = re.compile(
    r"<task-notification\b[^>]*>.*?(?:</task-notification>\s*|$)"
    r"|<system[-_](?:notification|reminder)\b[^>]*>.*?</system[-_](?:notification|reminder)>\s*"
    r"|<local-command-(?:stdout|stderr|caveat)\b[^>]*>.*?</local-command-(?:stdout|stderr|caveat)>\s*",
    re.S | re.IGNORECASE,
)
_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]+")
_LATIN = re.compile(r"[a-z0-9_]+(?:[.\-][a-z0-9_]+)*")
# Single-letter experiment groups ("B组", "A、C两个组") and option labels ("选B", "方案 B") would otherwise
# vanish because single Latin letters are dropped and "组" is a single character.
_GROUP_TAG = re.compile(
    r"(?<![a-z0-9])([a-z](?:\s*[、/与和及或,，]\s*[a-z])*)\s*(?:两|三|四|各)?个?组",
    re.IGNORECASE,
)
_SCHEME_TAG = re.compile(r"(?:方案|选项|选)\s*([a-z])(?![a-z0-9])|(?<![a-z0-9])([a-z])\s*方案", re.IGNORECASE)
_LATIN_STOP = {
    "the", "a", "an", "is", "are", "was", "be", "to", "of", "in", "on", "for", "and", "or", "it",
    "this", "that", "with", "as", "at", "by", "we", "i", "you", "my", "me", "do", "does", "what",
    "how", "why", "can", "could", "please", "should", "would", "will", "use", "used", "using",
}


def strip_memory_context(text: str) -> str:
    cleaned = MEMORY_CONTEXT_RE.sub("", text or "")
    cleaned = SYSTEM_NOISE_RE.sub("", cleaned)
    return cleaned.strip()


# Characters that carry no topic on their own: a word made only of them is dropped.
_CJK_STOP = set("的了吗呢吧啊呀哦嗯是在和与及或我你他她它们这那么个一也都就还把被给让哪什怎样些")
# One-character words are kept when they can be the whole point of a short question ("吃", "读", "药");
# these are the frequent ones that never are.
_SINGLE_STOP = set("对用帮能要会有说做去来到想看上下中为从以而但很再又才将没不好多少过得着之其")
_dictionary_lock = threading.Lock()
# Each added name, with how it was segmented before it was added. Both forms are emitted, so text indexed
# before the name was learned ("千帆 / 记忆") and text indexed after ("千帆记忆") still meet.
_dictionary: dict[str, tuple[str, ...]] = {}


@lru_cache(maxsize=1)
def _jieba():
    import jieba

    jieba.setLogLevel(60)
    jieba.initialize()
    return jieba


def add_words(words: Iterable[str]) -> int:
    """Teach the segmenter names it would otherwise split ("千帆记忆" → 千帆 / 记忆). Returns how many were new.

    Only CJK names of 2..20 characters are added; Latin names are already split on spaces and punctuation."""
    global _dictionary
    fresh = {w.strip().casefold() for w in words if w and 2 <= len(w.strip()) <= 20 and _CJK_RUN.fullmatch(w.strip())}
    with _dictionary_lock:
        fresh -= _dictionary.keys()
        if not fresh:
            return 0
        seg = _jieba()
        pieces = {w: tuple(p for p in seg.lcut(w) if p != w) for w in fresh}
        for word in sorted(fresh):
            seg.add_word(word, freq=max(seg.dt.suggest_freq(word, tune=False), 10))
        _dictionary = {**_dictionary, **pieces}  # replaced whole: readers never see a half-built map
    return len(fresh)


def dictionary() -> frozenset[str]:
    return frozenset(_dictionary)


def is_guess(word: str) -> bool:
    """A CJK word jieba's HMM made up ("库用" from 组件库用哪个); real words are in its dictionary or ours."""
    return bool(_CJK_RUN.fullmatch(word)) and len(word) > 1 and word not in _jieba().dt.FREQ and word not in _dictionary


def bg_word_freq(word: str) -> int:
    """General-language word count from jieba's built-in corpus (0 for unknown or custom terms)."""
    return int(_jieba().dt.FREQ.get(word, 0))


def bg_total_freq() -> int:
    """Total token count of jieba's built-in general-language dictionary (~60.1M)."""
    return int(_jieba().dt.total) or 60_000_000


def is_everyday(word: str) -> bool:
    """A single Chinese character ("存", "新"): too loose to name a topic by itself."""
    return len(word) == 1 and bool(_CJK_RUN.fullmatch(word))


def _keep(word: str, out: dict[str, None]) -> None:
    if all(ch in _CJK_STOP for ch in word) or (len(word) == 1 and word in _SINGLE_STOP):
        return
    out[word] = None


def _cjk_terms(run: str, out: dict[str, None]) -> None:
    seg = _jieba()
    learned = _dictionary
    for word in seg.cut_for_search(run, HMM=True):
        _keep(word, out)
        if word in learned:
            for piece in learned[word]:
                _keep(piece, out)
        elif len(word) > 1 and word not in seg.dt.FREQ:
            # Guessed by the HMM, not a known word: "隐式" is right, "库用" (组件库用哪个) is not.
            # Its dictionary pieces are kept too, so a wrong guess still leaves the real words.
            for piece in seg.lcut(word, HMM=False):
                _keep(piece, out)


def terms(text: str) -> list[str]:
    """Return de-duplicated search terms in first-seen order."""
    text = (text or "").casefold()
    out: dict[str, None] = {}
    for run in _CJK_RUN.findall(text):
        _cjk_terms(run, out)
    for match in _GROUP_TAG.finditer(text):
        for letter in re.findall(r"[a-z]", match.group(1)):
            out[f"{letter}组"] = None
    for match in _SCHEME_TAG.finditer(text):
        letter = match.group(1) or match.group(2)
        if letter:
            out[f"方案{letter}"] = None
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
    elif "今天" in folded or "today" in folded or re.search(r"刚才|刚刚|\bjust now\b", folded):
        span = (today, today + timedelta(seconds=86400))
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


_HISTORICAL = re.compile(
    r"上次|之前|当时|当初|那年|那次|上一次|最早|第一次|曾经|以前"
    r"|\b(?:last time|previously|back when|originally|first time|used to)\b",
    re.IGNORECASE,
)


def is_historical(query: str) -> bool:
    """The question is about a past point in time rather than now, so age should not affect ranking."""
    return bool(_HISTORICAL.search(query or ""))


_LATEST = re.compile(
    r"最新|刚才|刚刚|新制作|新做|刚做|刚改|刚生成|新生成|最新一版|最新版|目前最新"
    r"|\b(?:latest|newest|just now|most recent)\b",
    re.IGNORECASE,
)


def is_latest(query: str) -> bool:
    """The user explicitly asks for the newest artifact or decision, so freshness should weigh steeply."""
    return bool(_LATEST.search(query or "")) and not is_historical(query)


def truncate(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"

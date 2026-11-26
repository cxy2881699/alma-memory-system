"""Word rarity for recall: rare words carry the meaning of a question, common ones only open wide, unrelated areas.

Counted over the recallable memories and the users' own turns. Memories alone are written in a formal
register by the extraction model, so spoken words such as "其实" look rare there while every user says them.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

from .text import is_everyday, is_guess

# Query words kept for scoring: the most informative ones, so a long prompt does not dilute a real match.
QUERY_KEY_TERMS = 20
# Words no memory contains ("面部", "ccswitch") may be what the question is about, or bigram noise of a long
# prompt ("如获"); the two cannot be told apart, so a few of them stay in the denominator. Then filler words
# alone can never cover a question whose subject the library does not hold.
UNKNOWN_KEY_TERMS = 3
# One matched word suffices only when it is most of what the question says.
DOMINANT_KEY_SHARE = 0.5
# Spoken filler: rare in the formal text the extraction model writes, so df alone mistakes it for a topic.
STOP_TERMS = frozenset(
    "其实 可以 如果 但是 因为 所以 然后 这样 那样 现在 已经 还是 就是 一下 一个 什么 怎么 为什么 是否 能否 "
    "并且 而且 或者 比如 例如 所有 一些 这些 那些 这种 那种 目前 当前 感觉 觉得 认为 应该 需要 可能 甚至 "
    "我们 你们 他们 自己 一定 非常 比较 还有 之后 之前 以后 时候 东西 问题 情况 方面 进行 帮我 给我 "
    "不要 不能 影响 使用 开发 一下 看看 看到 能够 可能 起来 出来 一起 直接 只是 只有 其他 有些 很多 "
    "继续 开始 两个 地方".split()
)


@dataclass(frozen=True)
class TermStats:
    """Document frequency over a corpus of term sets, plus which terms any memory contains."""

    docs: int
    df: Counter = field(default_factory=Counter)
    memory_terms: frozenset[str] = frozenset()
    # How many memories each entity is about, out of `memories`.
    entity_df: dict[str, int] = field(default_factory=dict)
    memories: int = 0

    @classmethod
    def build(cls, documents: Iterable[set[str]], memory_terms: Iterable[str] = (),
              entity_df: dict[str, int] | None = None, memories: int = 0) -> "TermStats":
        df: Counter = Counter()
        count = 0
        for document in documents:
            df.update(document)
            count += 1
        return cls(count, df, frozenset(memory_terms), dict(entity_df or {}), memories)

    def entity_is_common(self, entity_id: str, ratio: float, min_docs: int) -> bool:
        """An entity most memories are about ("Alma" in Alma's own library) says nothing about which one is meant."""
        return self.memories >= min_docs and self.entity_df.get(entity_id, 0) / self.memories > ratio

    def idf(self, term: str) -> float:
        # +1 keeps a word that every document shares from weighing nothing in a tiny library.
        return math.log((self.docs + 1) / (self.df.get(term, 0) + 1)) + 1.0

    def is_common(self, term: str, ratio: float, min_docs: int) -> bool:
        """Present in more than `ratio` of the corpus. A small corpus cannot tell, so nothing is common there."""
        return self.docs >= min_docs and self.df.get(term, 0) / self.docs > ratio


@dataclass(frozen=True)
class QueryKeys:
    """The query's informative words and their weights; `unmatched` is weight no memory can cover."""

    weights: dict[str, float]
    unmatched: float = 0.0
    # Keys rare enough to identify a topic on their own; generic words such as "研究" or "使用" are not.
    rare: frozenset[str] = frozenset()

    @property
    def total(self) -> float:
        return sum(self.weights.values()) + self.unmatched

    def coverage(self, document_terms: set[str]) -> float:
        """Share of the query's information found in the document, 0..1."""
        total = self.total
        if total <= 0:
            return 0.0
        return sum(w for t, w in self.weights.items() if t in document_terms) / total

    def matches(self, document_terms: set[str], min_coverage: float) -> bool:
        """Enough of the question is in the document, by more than one generic word.

        Needs a topic-specific word, and either two of the question's words or one that carries half
        of it: "研究…怎么使用" sharing only "研究" with a memory is not about that memory."""
        hit = [t for t in self.weights if t in document_terms]
        if not (self.rare & document_terms) or self.coverage(document_terms) < min_coverage:
            return False
        # A shared single character ("存", "新") is too loose to count as a second matching word.
        topical = [t for t in hit if not is_everyday(t)]
        return len(topical) >= 2 or any(self.weights[t] / self.total >= DOMINANT_KEY_SHARE for t in topical)


def query_keys(query_terms: Iterable[str], stats: TermStats, common_ratio: float, min_docs: int,
               rare_ratio: float = 0.08) -> QueryKeys:
    """The query's informative words: up to 20 that memories contain, plus a few that none contains."""
    known = stats.memory_terms
    unique = {t for t in query_terms if t not in STOP_TERMS and not stats.is_common(t, common_ratio, min_docs)}
    matchable = {t: stats.idf(t) for t in unique if not known or t in known}
    top = sorted(matchable.items(), key=lambda item: (-item[1], item[0]))[:QUERY_KEY_TERMS]
    # A small library lacks most words of any question, so only a large one can say a topic is missing.
    # Words the segmenter only guessed are left out: a library lacking "库用" says nothing about the question.
    unknown = sorted((stats.idf(t), t) for t in unique if known and t not in known and not is_guess(t))[-UNKNOWN_KEY_TERMS:] \
        if stats.docs >= min_docs else []
    # A small library cannot tell generic from specific, so every key counts as specific there.
    # A single character can be rare in a small library yet name no topic.
    rare = {t for t, _ in top if not is_everyday(t)
            and (stats.docs < min_docs or stats.df.get(t, 0) / stats.docs <= rare_ratio)}
    return QueryKeys(dict(top), sum(w for w, _ in unknown), frozenset(rare))

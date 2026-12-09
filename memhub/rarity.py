"""Word rarity for recall: rare words carry the meaning of a question, common ones only open wide, unrelated areas.

Counted over the recallable memories and the users' own turns. Memories alone are written in a formal
register by the extraction model, so spoken words such as "其实" look rare there while every user says them.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

from .text import bg_total_freq, bg_word_freq, is_everyday, is_guess

# Query words kept for scoring: the most informative ones, so a long prompt does not dilute a real match.
QUERY_KEY_TERMS = 20
# Words no memory contains ("面部", "ccswitch") may be what the question is about, or bigram noise of a long
# prompt ("如获"); the two cannot be told apart, so a few of them stay in the denominator. Then filler words
# alone can never cover a question whose subject the library does not hold.
UNKNOWN_KEY_TERMS = 3
# One matched word suffices only when it is most of what the question says.
DOMINANT_KEY_SHARE = 0.5
# Dirichlet smoothing strength against jieba's general-Chinese background frequency distribution.
PRIOR_STRENGTH = 250.0
# Words with count >= 10,000 in jieba's 60M-word general corpus ("研究", "希望", "原因", "结果", "执行", "完全")
# appear across all subjects in everyday Chinese and cannot vouch for a specific topic on their own.
BG_COMMON_FREQ = 10_000
# Spoken filler: rare in the formal text the extraction model writes, so df alone mistakes it for a topic.
STOP_TERMS = frozenset(
    "其实 可以 如果 但是 因为 所以 然后 这样 那样 现在 已经 还是 就是 一下 一个 什么 怎么 怎样 为什么 是否 能否 "
    "并且 而且 或者 比如 例如 所有 一些 这些 那些 这种 那种 目前 当前 感觉 觉得 认为 应该 需要 可能 甚至 "
    "我们 你们 他们 自己 一定 非常 比较 还有 之后 之前 以后 时候 东西 问题 情况 方面 进行 帮我 给我 "
    "不要 不能 不是 不再 不会 没有 影响 使用 开发 看看 看到 能够 起来 出来 一起 直接 只是 只有 其他 有些 很多 "
    "继续 开始 两个 地方 哪里 哪个 哪儿 哪家 那块 那个 这个 这里 那里 多少 几个 一点".split()
)
# Cross-domain meta/evaluation words: kept in weights to reinforce a real subject match, but never allowed
# to act as a standalone topic voucher (`keys.rare`) once the library has grown past cold-start.
GENERIC_META_TERMS = frozenset(
    "希望 最终 最好 最新 效果 版本 修改 文件 软件 方案 方法 功能 内容 部分 阶段 状态 方式 模式 "
    "结果 原因 执行 完全 过程 整体 全部 基本 一般 正常".split()
)
_LOCAL_SCHEME_RE = re.compile(r"^方案[a-z]$")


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
        # Smooth local df with general-Chinese background frequency so everyday words ("希望", "最终", "研究")
        # do not outweigh true domain terms in a small personal library.
        p_bg = (bg_word_freq(term) / bg_total_freq()) if not term.isascii() else 0.0
        eff_docs = max(self.docs, 50) if p_bg > 0 else self.docs
        eff_df = self.df.get(term, 0) + PRIOR_STRENGTH * p_bg * eff_docs
        return math.log((eff_docs + 1) / (eff_df + 1)) + 1.0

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


def _is_topic_rare(term: str, stats: TermStats, min_docs: int, rare_ratio: float,
                   protected_terms: frozenset[str]) -> bool:
    if is_everyday(term) or _LOCAL_SCHEME_RE.match(term):
        return False
    if stats.docs < min_docs:
        return True
    if term in protected_terms:
        return stats.df.get(term, 0) / stats.docs <= rare_ratio
    if term in GENERIC_META_TERMS:
        return False
    if not term.isascii() and bg_word_freq(term) >= BG_COMMON_FREQ:
        return False
    return stats.df.get(term, 0) / stats.docs <= rare_ratio


def query_keys(query_terms: Iterable[str], stats: TermStats, common_ratio: float, min_docs: int,
               rare_ratio: float = 0.06, protected_terms: frozenset[str] = frozenset()) -> QueryKeys:
    """The query's informative words: up to 20 that memories contain, plus a few that none contains."""
    known = stats.memory_terms
    unique = {t for t in query_terms if t not in STOP_TERMS and not stats.is_common(t, common_ratio, min_docs)}
    matchable = {t: stats.idf(t) for t in unique if not known or t in known}
    top = sorted(matchable.items(), key=lambda item: (-item[1], item[0]))[:QUERY_KEY_TERMS]
    # A small library lacks most words of any question, so only a large one can say a topic is missing.
    # Words the segmenter only guessed are left out: a library lacking "库用" says nothing about the question.
    unknown = sorted((stats.idf(t), t) for t in unique if known and t not in known and not is_guess(t))[-UNKNOWN_KEY_TERMS:] \
        if stats.docs >= min_docs else []
    # Everyday high-frequency words and cross-domain meta words ("研究", "希望", "最终", "版本", "文件")
    # cannot vouch for a topic on their own even when local df happens to be low.
    rare = {t for t, _ in top if _is_topic_rare(t, stats, min_docs, rare_ratio, protected_terms)}
    return QueryKeys(dict(top), sum(w for w, _ in unknown), frozenset(rare))

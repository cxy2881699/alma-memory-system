"""Write-time understanding of a memory: inference, when it applies, domain and categories.

The model proposes these with each new or rewritten memory. They are its own reading, not the user's
words, so they need no verbatim evidence; this module only bounds and cleans them.
"""
from __future__ import annotations

import re
from typing import Any

DOMAINS = ("个人资料", "健康用药", "饮食", "生活习惯", "喜好", "人际关系", "工作项目", "工具环境", "代码规范", "其他")
MAX_CATEGORY_DEPTH = 3
MAX_CATEGORY_MEMBERS = 6
MAX_SENTENCE_CHARS = 200
CATEGORY_CHARS = (2, 20)
# "用户日常生活中" fits every question; a scene that vague would make the scene route match everything.
_VAGUE_SCENE = re.compile(r"^(?:用户)?(?:在)?(?:日常(?:生活)?|生活|工作|平时|任何|所有|各种)(?:中|时|场景)?[。.]?$")


def _sentence(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:MAX_SENTENCE_CHARS]


def category_name(value: Any) -> str:
    """One category or member name: single-spaced, case-folded for Latin, 2..20 characters; "" when unusable."""
    name = re.sub(r"\s+", " ", str(value or "")).strip().strip("，,。.;；").casefold()
    low, high = CATEGORY_CHARS
    return name if low <= len(name) <= high else ""


def _names(raw: Any, limit: int, exclude: set[str] = frozenset()) -> list[str]:
    if not isinstance(raw, list):
        return []
    names = [n for n in (category_name(x) for x in raw) if n and n not in exclude]
    return list(dict.fromkeys(names))[:limit]


def parse(proposal: dict[str, Any]) -> dict[str, Any]:
    """The understanding fields of one proposal, cleaned; fields the model left out are absent."""
    out: dict[str, Any] = {}
    for key in ("inference", "applies_when"):
        if key in proposal:
            out[key] = _sentence(proposal.get(key))
    if out.get("applies_when") and _VAGUE_SCENE.match(out["applies_when"]):
        out["applies_when"] = ""
    if "domain" in proposal:
        domain = _sentence(proposal.get("domain"))
        out["domain"] = domain if domain in DOMAINS else ("其他" if domain else "")
    if "categories" in proposal:
        out["categories"] = _names(proposal.get("categories"), MAX_CATEGORY_DEPTH)
        # Members belong to the most specific category; without one they have nowhere to hang.
        out["category_members"] = _names(proposal.get("category_members"), MAX_CATEGORY_MEMBERS,
                                         set(out["categories"])) if out["categories"] else []
    return out

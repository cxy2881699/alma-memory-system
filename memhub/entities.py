"""Entity names: normalisation, deterministic ids and alias linking in free text."""
from __future__ import annotations

import re
from collections.abc import Iterable

from .models import Entity, stable_id

# Words that look like names but refer to nothing stable; never linked on their own.
STOP_NAMES = {
    "我", "你", "他", "她", "它", "我们", "你们", "他们", "大家", "自己", "今天", "明天", "昨天", "现在",
    "项目", "公司", "同事", "朋友", "老板", "领导", "客户", "用户", "家里", "这里", "那里", "东西", "问题",
    "事情", "时间", "工作", "会议", "文档", "代码", "系统", "服务", "数据", "模型", "记忆", "这个", "那个",
    "the", "it", "this", "that", "app", "api", "user", "project", "code", "system",
}


def normalize(name: str) -> str:
    return re.sub(r"\s+", " ", name or "").strip().casefold()


def linkable(name: str) -> bool:
    key = normalize(name)
    return 2 <= len(key) <= 60 and key not in STOP_NAMES


def entity_id_for(space: str, entity_type: str, name: str) -> str:
    return stable_id("ent", space, entity_type, normalize(name))


def _bounded(text: str, start: int, end: int) -> bool:
    """Latin aliases must be whole words: "api" is not linked inside "rapid"."""
    before = text[start - 1] if start > 0 else " "
    after = text[end] if end < len(text) else " "
    return not (before.isascii() and before.isalnum()) and not (after.isascii() and after.isalnum())


def link(text: str, entities: Iterable[Entity]) -> list[str]:
    """Ids of entities whose name or alias occurs in text; longer aliases win overlapping spans."""
    low = (text or "").casefold()
    aliases = sorted({(normalize(a), e.id) for e in entities for a in e.names() if linkable(a)}, key=lambda p: -len(p[0]))
    taken: list[tuple[int, int]] = []
    found: dict[str, None] = {}
    for alias, entity_id in aliases:
        start = low.find(alias)
        while start >= 0:
            end = start + len(alias)
            if (not alias.isascii() or _bounded(low, start, end)) and not any(s < end and start < e for s, e in taken):
                taken.append((start, end))
                found[entity_id] = None
                break
            start = low.find(alias, start + 1)
    return list(found)

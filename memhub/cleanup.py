"""Find stored memories that are really records about the memory system itself, and retire them after review.

Scanning never changes anything: it writes the candidates to a file the user edits. Only applying that
file deprecates memories, and deprecation keeps the history, so every step can be undone.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .models import RECALLABLE

if TYPE_CHECKING:
    from .hub import MemoryHub

META_PATTERN = re.compile(
    r"检索无命中|无命中|未命中|没有命中|记忆系统|记忆库|记忆 ?Hub|Hub 返回|召回结果|检索结果"
    r"|\brecall\b|\bmemory hub\b|\bmemory_context\b",
    re.IGNORECASE,
)
CLEANUP_ACTOR = "cleanup"
CLEANUP_REASON = "元记忆清理"


def scan_meta(hub: MemoryHub) -> dict[str, Any]:
    """List recallable memories whose content matches META_PATTERN and write them to a review file."""
    items = []
    for memory in hub.repository.list_memories():
        if memory.status not in RECALLABLE:
            continue
        matched = sorted({m.group(0) for m in META_PATTERN.finditer(memory.content)})
        if matched:
            items.append({"id": memory.id, "content": memory.content, "matched": matched})
    path = hub.home / f"cleanup-meta-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "listed", "count": len(items), "file": str(path), "items": items,
            "next": f"检查并删掉不想清理的条目后，运行 mem cleanup meta --apply {path}"}


def _reviewed_ids(path: Path) -> list[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取清理文件 {path}：{exc}") from exc
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError(f"清理文件格式不对：{path} 需要包含 items 列表")
    if not all(isinstance(item, dict) for item in items):
        raise ValueError("清理文件里每一项都需要是带 id 的对象")
    ids = [item.get("id") for item in items]
    if not all(isinstance(i, str) and i for i in ids):
        raise ValueError("清理文件里每一项都需要 id")
    return list(dict.fromkeys(ids))


def apply_meta(hub: MemoryHub, path: str | Path) -> dict[str, Any]:
    """Deprecate exactly the memories left in a reviewed scan file.

    Ids already gone are skipped; one failing id does not stop the rest, and every outcome is reported."""
    done, skipped, failed = [], [], []
    for memory_id in _reviewed_ids(Path(path).expanduser()):
        memory = hub.repository.get_memory(memory_id)
        if memory is None or memory.status not in RECALLABLE:
            skipped.append(memory_id)
            continue
        try:
            hub.deprecate(memory_id, actor=CLEANUP_ACTOR, reason=CLEANUP_REASON)
        except Exception as exc:
            failed.append({"id": memory_id, "error": f"{type(exc).__name__}: {exc}"[:200]})
            continue
        done.append(memory_id)
    hub.runtime.audit("cleanup.meta", {"deprecated": len(done), "skipped": len(skipped), "failed": len(failed),
                                       "file": str(path)[:300]})
    return {"status": "partial" if failed else "applied", "deprecated": done, "skipped": skipped, "failed": failed}

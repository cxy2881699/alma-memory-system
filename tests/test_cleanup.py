from __future__ import annotations

import json

import pytest

from memhub.cleanup import apply_meta, scan_meta
from memhub.models import MemoryStatus


def test_cleanup_meta_lists_then_applies(hub, two_agents):
    a, _ = two_agents
    hub.remember(a, "Agent 检索 Parfit 无命中", scope="user", memory_type="event")
    hub.remember(a, "记忆 Hub 返回了 5 条记忆", scope="user", memory_type="event")
    hub.remember(a, "项目支付方案使用 Polar", scope="user", memory_type="decision")

    listed = scan_meta(hub)
    assert listed["count"] == 2
    assert all(m.status == MemoryStatus.active for m in hub.repository.list_memories())  # scanning changes nothing

    path = listed["file"]
    data = json.loads(open(path, encoding="utf-8").read())
    keep = next(i for i in data["items"] if "Hub" in i["content"])
    data["items"].remove(keep)  # the user keeps this one
    open(path, "w", encoding="utf-8").write(json.dumps(data, ensure_ascii=False))

    result = apply_meta(hub, path)
    statuses = {m.content: m.status for m in hub.repository.list_memories()}
    assert len(result["deprecated"]) == 1
    assert statuses["Agent 检索 Parfit 无命中"] == MemoryStatus.deprecated
    assert statuses["记忆 Hub 返回了 5 条记忆"] == MemoryStatus.active
    assert statuses["项目支付方案使用 Polar"] == MemoryStatus.active
    assert apply_meta(hub, path)["skipped"] == result["deprecated"]  # applying twice is harmless


def test_cleanup_meta_rejects_malformed_file(hub, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"items": [{"content": "no id"}]}')
    with pytest.raises(ValueError):
        apply_meta(hub, bad)
    with pytest.raises(ValueError):
        apply_meta(hub, tmp_path / "missing.json")

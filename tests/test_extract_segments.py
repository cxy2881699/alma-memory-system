import json

import pytest

from conftest import use_fake_gateway
from test_cognition import add, turn


def long_reply(paragraphs: int = 300) -> str:
    return "\n\n".join(f"段落{i}：" + "细节" * 500 for i in range(paragraphs))


@pytest.mark.asyncio
async def test_overlong_turn_is_extracted_in_segments_and_nothing_is_cut(hub, two_agents, project_dir):
    a, _ = two_agents
    fake = use_fake_gateway(hub, [
        {"memories": [add("生产数据库是 PostgreSQL", "数据库用 PostgreSQL")]},
        {"memories": [add("缓存层用 Redis", "数据库用 PostgreSQL")]},
    ] + [{"memories": []}] * 10)
    reply = long_reply()
    turn(hub, a, "数据库用 PostgreSQL", reply, cwd=project_dir, index=0)
    await hub.process_pending()
    calls = [c[1] for c in fake.calls]
    assert len(calls) >= 2
    assert all(c["TURN"]["user"] == "数据库用 PostgreSQL" for c in calls)
    assert all(c["TURN"].get("segment") for c in calls)
    assert "EARLIER_SEGMENTS" not in calls[0]
    assert "生产数据库是 PostgreSQL" in calls[1]["EARLIER_SEGMENTS"]
    seen = "".join(c["TURN"]["assistant"] for c in calls)
    assert "段落0：" in seen and "段落299：" in seen


@pytest.mark.asyncio
async def test_short_turn_is_one_call_without_earlier_segments(hub, two_agents, project_dir):
    a, _ = two_agents
    fake = use_fake_gateway(hub, [{"memories": []}])
    turn(hub, a, "数据库用 PostgreSQL", "好的", cwd=project_dir, index=0)
    await hub.process_pending()
    assert len(fake.calls) == 1
    assert "EARLIER_SEGMENTS" not in fake.calls[0][1]


@pytest.mark.asyncio
async def test_short_reply_search_query_is_built_from_previous_turn(hub, two_agents, project_dir):
    a, _ = two_agents
    fake = use_fake_gateway(hub, [{"memories": []}, {"memories": []}])
    turn(hub, a, "缓存方案讨论", "方案一用 Redis，方案二用本地缓存。", cwd=project_dir, index=0)
    turn(hub, a, "继续", cwd=project_dir, index=1)
    await hub.process_pending()
    call = next(c[1] for c in fake.calls if c[1]["TURN"]["user"].startswith("继续"))
    assert "continuation" in json.dumps(call["TURN"], ensure_ascii=False).lower() or call["TURN"].get("user_note")
    assert "Redis" in json.dumps(call["CONTEXT"], ensure_ascii=False)

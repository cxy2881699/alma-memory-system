import json

import pytest

from conftest import use_fake_gateway
from test_cognition import add, turn
from memhub.models import SourceEvent, stable_id, utcnow


def call_for(fake, prefix):
    return next(c[1] for c in fake.calls if c[1]["TURN"]["user"].startswith(prefix))


@pytest.mark.asyncio
async def test_short_reply_sees_previous_assistant_message_beyond_600_chars(hub, two_agents, project_dir):
    a, _ = two_agents
    fake = use_fake_gateway(hub, [{"memories": []}, {"memories": []}])
    long_reply = "方案一：" + "细节" * 600 + "结论：推荐方案二。"
    turn(hub, a, "讨论缓存方案", long_reply, cwd=project_dir, index=0)
    turn(hub, a, "直接修改1+2", cwd=project_dir, index=1)
    await hub.process_pending()
    ctx = json.dumps(call_for(fake, "直接修改")["CONTEXT"], ensure_ascii=False)
    assert "讨论缓存方案" in ctx and "推荐方案二" in ctx


@pytest.mark.asyncio
async def test_known_memories_carry_why_they_are_shown(hub, two_agents, project_dir):
    a, _ = two_agents
    fake = use_fake_gateway(hub, [{"memories": [add("生产数据库是 PostgreSQL", "数据库用 PostgreSQL")]}, {"memories": []}])
    turn(hub, a, "数据库用 PostgreSQL", cwd=project_dir, index=0)
    await hub.process_pending()
    turn(hub, a, "数据库现在是什么", cwd=project_dir, index=1)
    await hub.process_pending()
    known = call_for(fake, "数据库现在")["KNOWN_MEMORIES"]
    assert known and all(k["via"] in {"just_shown", "search", "entity", "category", "episode"} for k in known)
    assert any("PostgreSQL" in k["content"] for k in known)


def test_ingest_keeps_whole_text_and_offloads_big_tool_output(hub, two_agents):
    a, _ = two_agents
    big = "长" * 50000
    out = "o" * 100000
    event = SourceEvent(event_id=stable_id("evt", a, "s9", "0"), agent_id=a, session_id="s9", turn_index=0,
                        space="user/shared", occurred_at=utcnow(), user_text=big, assistant_text=big,
                        tools=[{"name": "Bash", "target": "ls", "result": out}])
    hub.cognition.ingest_many([event], author=a)
    stored = hub.repository.get_event(event.event_id)
    assert len(stored.user_text) == 50000 and len(stored.assistant_text) == 50000
    assert stored.tools[0].get("result_blob") and "result" not in stored.tools[0]
    assert hub.repository.resolved_tools(stored)[0]["result"] == out

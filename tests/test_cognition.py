from __future__ import annotations

import pytest

from conftest import use_fake_gateway
from memhub.models import Claim, MemoryStatus, SourceEvent, stable_id, utcnow


def turn(hub, agent: str, user: str, assistant: str = "好的。", session: str = "s1", index: int = 0, cwd: str = "") -> SourceEvent:
    project = hub.projects.resolve(cwd) if cwd else None
    event = SourceEvent(
        event_id=stable_id("evt", agent, session, str(index)), agent_id=agent, session_id=session, turn_index=index,
        space=project.space if project else "user/shared", project_id=project.project_id if project else "",
        occurred_at=utcnow(), user_text=user, assistant_text=assistant,
    )
    hub.cognition.ingest_many([event], author=agent)
    return event


def add(content: str, quote: str, **extra) -> dict:
    return {"op": "add", "type": "decision", "scope": "project", "content": content, "epistemic": "explicit",
            "evidence": [{"role": "user", "quote": quote}], **extra}


@pytest.mark.asyncio
async def test_turns_wait_for_a_model_and_are_never_turned_into_noise(hub, two_agents):
    a, _ = two_agents
    use_fake_gateway(hub, configured=False)
    turn(hub, a, "帮我把登录页的按钮改成蓝色")
    assert await hub.process_pending() == 0
    assert hub.repository.list_memories() == []
    assert hub.status()["unprocessed_turns"] == 1
    assert hub.runtime.list_jobs()[0]["status"] == "pending"


@pytest.mark.asyncio
async def test_extraction_adds_grounded_memories_and_drops_ungrounded(hub, two_agents, project_dir):
    a, b = two_agents
    fake = use_fake_gateway(hub, [{"memories": [
        add("项目支付方案使用 Polar", "支付就用 Polar 吧", keywords=["payment"]),
        add("用户住在火星", "我住在火星"),
        {"op": "add", "type": "fact", "content": "推断没有条件", "epistemic": "inferred",
         "evidence": [{"role": "user", "quote": "支付就用 Polar 吧"}]},
    ]}])
    event = turn(hub, a, "支付就用 Polar 吧，它支持中国卖家", cwd=project_dir)
    assert await hub.process_pending() == 1
    memories = hub.repository.list_memories()
    assert [m.content for m in memories] == ["项目支付方案使用 Polar"]
    assert memories[0].space.startswith("project/") and memories[0].evidence[0].event_id == event.event_id
    payload = fake.calls[0][1]
    assert payload["PROJECT"] == "shop" and payload["TURN"]["user"].startswith("支付就用")
    assert hub.recall(b, "支付用的哪家", cwd=project_dir)["items"]
    assert hub.status()["unprocessed_turns"] == 0


@pytest.mark.asyncio
async def test_known_memories_are_updated_superseded_or_supported(hub, two_agents, project_dir):
    a, _ = two_agents
    use_fake_gateway(hub, [{"memories": [add("生产数据库是 PostgreSQL", "数据库用 PostgreSQL")]}])
    turn(hub, a, "数据库用 PostgreSQL", cwd=project_dir, index=0)
    await hub.process_pending()
    old = hub.repository.list_memories()[0]

    fake = use_fake_gateway(hub, [{"memories": [{
        "op": "supersede", "target_id": old.id, "type": "decision", "scope": "project",
        "content": "生产数据库迁移到 MySQL 8", "epistemic": "explicit",
        "evidence": [{"role": "user", "quote": "数据库已经迁移到 MySQL 8"}]}]}])
    turn(hub, a, "数据库已经迁移到 MySQL 8 了", cwd=project_dir, index=1)
    await hub.process_pending()
    assert old.id in [m["id"] for m in fake.calls[0][1]["KNOWN_MEMORIES"]]
    statuses = {m.content: m.status for m in hub.repository.list_memories()}
    assert statuses == {"生产数据库是 PostgreSQL": MemoryStatus.superseded, "生产数据库迁移到 MySQL 8": MemoryStatus.active}
    items = hub.recall(a, "生产数据库", cwd=project_dir)["items"]
    assert [i["memory"]["content"] for i in items] == ["生产数据库迁移到 MySQL 8"]

    current = next(m for m in hub.repository.list_memories() if m.status == MemoryStatus.active)
    use_fake_gateway(hub, [{"memories": [{"op": "support", "target_id": current.id,
                                          "evidence": [{"role": "user", "quote": "确认一下用的是 MySQL 8"}]}]}])
    turn(hub, a, "确认一下用的是 MySQL 8", cwd=project_dir, index=2)
    await hub.process_pending()
    supported = hub.repository.get_memory(current.id)
    assert len(supported.evidence) == 2 and supported.revision == 2
    assert len([m for m in hub.repository.list_memories() if m.status == MemoryStatus.active]) == 1


@pytest.mark.asyncio
async def test_same_fact_from_two_sessions_becomes_one_memory(hub, two_agents):
    a, b = two_agents
    use_fake_gateway(hub, [
        {"memories": [add("用户偏好用 pnpm 管理依赖", "我习惯用 pnpm", type="preference", scope="user")]},
        {"memories": [add("用户偏好用 pnpm 管理依赖", "还是 pnpm", type="preference", scope="user")]},
    ])
    turn(hub, a, "我习惯用 pnpm", session="s1")
    turn(hub, b, "还是 pnpm 吧", session="s2")
    await hub.process_pending()
    memories = hub.repository.list_memories()
    assert len(memories) == 1 and len(memories[0].evidence) == 2


@pytest.mark.asyncio
async def test_consolidation_merges_and_derives_insights_and_deprecation_cascades(hub, two_agents):
    a, _ = two_agents
    ids = [hub.remember(a, text, scope="user")["memory_ids"][0] for text in (
        "Next.js 构建时内存溢出，加 NODE_OPTIONS 解决", "Next.js 构建 OOM，调大 NODE_OPTIONS 内存", "Next.js 部署到 Vercel 构建很慢")]
    use_fake_gateway(hub, [{
        "merges": [{"keep_id": ids[0], "duplicate_ids": [ids[1]], "content": "Next.js 构建内存溢出时，调大 NODE_OPTIONS 的内存上限"}],
        "insights": [{"type": "experience", "content": "Next.js 项目构建问题多与内存和构建资源有关",
                      "conditions": "Next.js 构建失败或很慢时", "derived_from": [ids[0], ids[2]]}],
        "expire": [], "disputes": [], "reviews": [],
    }])
    result = await hub.consolidate()
    assert result["status"] == "ok" and result["summary"]["merge"] == 1 and result["summary"]["insight"] == 1
    assert hub.repository.get_memory(ids[1]).status == MemoryStatus.superseded
    insight = next(m for m in hub.repository.list_memories() if m.layer == "core")
    assert insight.derived_from == [ids[0], ids[2]]

    hub.deprecate(ids[2])
    assert hub.repository.get_memory(insight.id).status == MemoryStatus.review
    hub.deprecate(ids[0])
    assert hub.repository.get_memory(insight.id).status == MemoryStatus.deprecated


@pytest.mark.asyncio
async def test_deprecating_a_raw_turn_deprecates_what_came_only_from_it(hub, two_agents):
    a, _ = two_agents
    use_fake_gateway(hub, [{"memories": [add("部署在 Fly.io", "部署在 Fly.io", scope="user")]}])
    event = turn(hub, a, "我们部署在 Fly.io")
    await hub.process_pending()
    memory = hub.repository.list_memories()[0]
    hub.deprecate_event(event.event_id)
    assert hub.repository.get_memory(memory.id).status == MemoryStatus.deprecated
    hub.rebuild()
    assert not hub.recall(a, "部署")["items"]
    assert hub.repository.get_event(event.event_id) is not None  # the raw turn itself is kept


def propose(content: str, role: str, quote: str, **extra) -> dict:
    return {"op": "add", "type": "fact", "scope": "user", "content": content, "epistemic": "observed",
            "evidence": [{"role": role, "quote": quote}], **extra}


@pytest.mark.asyncio
async def test_agent_actions_are_never_rewritten_as_user_behavior(hub, two_agents):
    a, _ = two_agents
    user = "帮我把项目里的临时文件删掉"
    assistant = "已删除 3 个临时文件：a.tmp、b.tmp、c.tmp"
    fake = use_fake_gateway(hub, [{"memories": [
        propose("用户删除了项目里的 3 个临时文件", "assistant", "已删除 3 个临时文件"),
        propose("用户要求删除项目里的临时文件", "user", user, claim="user_instruction"),
        {"op": "add", "type": "preference", "scope": "user", "content": "用户习惯删除临时文件",
         "claim": "agent_action", "epistemic": "observed",
         "evidence": [{"role": "assistant", "quote": "已删除 3 个临时文件"}]},
        {"op": "add", "type": "event", "scope": "user", "content": "Agent 删除了 3 个临时文件",
         "claim": "agent_action", "epistemic": "observed",
         "evidence": [{"role": "assistant", "quote": "已删除 3 个临时文件"}]},
    ]}])
    event = turn(hub, a, user, assistant)
    assert await hub.process_pending() == 1
    payload = fake.calls[0][1]
    assert payload["TURN"]["assistant"].startswith("已删除") and payload["TURN"]["user"] == user

    memories = {m.content: m for m in hub.repository.list_memories()}
    # The Agent's action is not the user's behavior and not a user preference.
    assert "用户删除了项目里的 3 个临时文件" not in memories
    assert "用户习惯删除临时文件" not in memories
    # A request stays an instruction, attributed to the user's own words.
    instruction = memories["用户要求删除项目里的临时文件"]
    assert instruction.claim == Claim.user_instruction and instruction.evidence[0].role == "user"
    # A process record is allowed, but it says "Agent", never "用户".
    action = memories["Agent 删除了 3 个临时文件"]
    assert action.claim == Claim.agent_action and action.type == "event"
    # Agent actions are activity, not injectable user knowledge.
    assert all(item["memory"]["claim"] != "agent_action" for item in hub.recall(a, "删除临时文件")["items"])
    assert {m.id for m in memories.values() if m.claim == Claim.agent_action}.isdisjoint(
        {item["memory"]["id"] for item in hub.recall(a, "删除临时文件")["items"]})
    assert event.user_text == user


@pytest.mark.asyncio
async def test_user_fact_claim_defaults_and_backward_compatibility(hub, two_agents):
    a, _ = two_agents
    use_fake_gateway(hub, [{"memories": [add("用户偏好深色主题", "我喜欢深色主题", type="preference", scope="user")]}])
    turn(hub, a, "我喜欢深色主题", "好的，已记录。")
    await hub.process_pending()
    memory = hub.repository.list_memories()[0]
    assert memory.claim == Claim.user_fact
    # Memories written before the field existed load as user facts.
    raw = memory.model_dump(mode="json")
    raw.pop("claim")
    from memhub.models import Memory

    assert Memory.model_validate(raw).claim == Claim.user_fact


def observe(content: str, role: str, quote: str, epistemic: str = "observed", **extra) -> dict:
    return {"op": "add", "type": "event", "scope": "user", "content": content, "claim": "agent_observation",
            "epistemic": epistemic, "conditions": "仅推断" if epistemic == "inferred" else "",
            "evidence": [{"role": role, "quote": quote}], **extra}


@pytest.mark.asyncio
async def test_agent_observation_is_stored_only_when_grounded_in_agent_or_tool(hub, two_agents):
    a, _ = two_agents
    use_fake_gateway(hub, [{"memories": [
        observe("Agent 检索 Parfit 无命中", "assistant", "记忆库里没有 Parfit"),
        observe("Agent 记录用户说记忆库没结果", "user", "记忆库没结果"),
        observe("Agent 推断检索系统坏了", "assistant", "记忆库里没有 Parfit", epistemic="inferred"),
    ]}])
    turn(hub, a, "记忆库没结果吗", "记忆库里没有 Parfit 相关内容")
    await hub.process_pending()
    memories = {m.content: m for m in hub.repository.list_memories()}
    assert set(memories) == {"Agent 检索 Parfit 无命中"}
    assert memories["Agent 检索 Parfit 无命中"].claim == Claim.agent_observation


@pytest.mark.asyncio
async def test_agent_observation_cannot_support_a_user_memory(hub, two_agents):
    a, _ = two_agents
    use_fake_gateway(hub, [{"memories": [add("用户偏好 pnpm", "我用 pnpm", type="preference", scope="user")]}])
    turn(hub, a, "我用 pnpm", index=0)
    await hub.process_pending()
    target = hub.repository.list_memories()[0]
    use_fake_gateway(hub, [{"memories": [{**observe("Agent 看到 pnpm 已安装", "assistant", "pnpm 9.1.0 已安装"),
                                          "op": "update", "target_id": target.id}]}])
    turn(hub, a, "看下 pnpm 版本", "pnpm 9.1.0 已安装", index=1)
    await hub.process_pending()
    assert hub.repository.get_memory(target.id).content == "用户偏好 pnpm"


def test_extraction_lookup_sees_observations_but_recall_does_not(hub, two_agents):
    from memhub.models import Claim as C

    a, _ = two_agents
    hub.remember(a, "Agent 检索 Parfit 无命中", scope="user", memory_type="event")
    memory = hub.repository.list_memories()[0].model_copy(update={"claim": C.agent_observation})
    hub.cognition._commit(_changes(hub, memory), kind="explicit", actor=a)
    assert not hub.recaller.search("Parfit 检索", ["user/shared"])
    assert hub.recaller.search("Parfit 检索", ["user/shared"], skip_claims=frozenset({C.agent_action}))
    assert not hub.recall(a, "Parfit 检索")["items"]
    assert "Parfit" not in hub.hook_recall(a, "s", "Parfit 检索")["context"]


def _changes(hub, memory):
    from memhub.cognitive import Changes

    changes = Changes(hub.repository)
    changes.put(memory, "update")
    return changes


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["supersede", "dispute"])
async def test_agent_records_never_retire_a_user_memory(hub, two_agents, op):
    a, _ = two_agents
    use_fake_gateway(hub, [{"memories": [add("用户偏好 pnpm", "我用 pnpm", type="preference", scope="user")]}])
    turn(hub, a, "我用 pnpm", index=0)
    await hub.process_pending()
    target = hub.repository.list_memories()[0]
    use_fake_gateway(hub, [{"memories": [
        {**observe("Agent 看到 npm 已安装", "assistant", "npm 10 已安装"), "op": op, "target_id": target.id},
        {"op": op, "target_id": target.id, "type": "event", "scope": "user", "content": "Agent 安装了 npm",
         "claim": "agent_action", "epistemic": "observed", "evidence": [{"role": "assistant", "quote": "npm 10 已安装"}]},
    ]}])
    turn(hub, a, "pnpm 偏好改一下，装个 npm", "npm 10 已安装，pnpm 偏好未改", index=1)
    await hub.process_pending()
    assert hub.repository.get_memory(target.id).status == MemoryStatus.active
    assert {m.content for m in hub.repository.list_memories()} >= {"Agent 看到 npm 已安装", "Agent 安装了 npm"}


@pytest.mark.asyncio
async def test_agent_observation_must_be_an_event(hub, two_agents):
    a, _ = two_agents
    use_fake_gateway(hub, [{"memories": [{**observe("Agent 偏好检索 Parfit", "assistant", "记忆库里没有 Parfit"),
                                          "type": "preference"}]}])
    turn(hub, a, "查一下", "记忆库里没有 Parfit 相关内容")
    await hub.process_pending()
    assert hub.repository.list_memories() == []


@pytest.mark.asyncio
async def test_a_correction_sees_the_memory_the_agent_was_just_given(hub, two_agents, project_dir):
    """"不对，换了" shares no words with the memory it corrects; the delivery log still names it."""
    a, _ = two_agents
    use_fake_gateway(hub, [{"memories": [add("生产数据库是 PostgreSQL 16", "数据库用 PostgreSQL 16")]}])
    turn(hub, a, "数据库用 PostgreSQL 16", cwd=project_dir, session="s9", index=0)
    await hub.process_pending()
    old = hub.repository.list_memories()[0]
    hub.runtime.log_delivery(a, "s9", "我们的库是什么", [old.id], "recall-v2")
    hub.runtime.log_delivery(a, "other-session", "无关", ["mem_elsewhere"], "recall-v2")

    fake = use_fake_gateway(hub, [{"memories": []}])
    turn(hub, a, "不对，上个月就换了", cwd=project_dir, session="s9", index=1)
    await hub.process_pending()
    known = fake.calls[0][1]["KNOWN_MEMORIES"]
    assert [(m["id"], m.get("just_shown")) for m in known] == [(old.id, True)]

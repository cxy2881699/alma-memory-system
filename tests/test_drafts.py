import pytest

from conftest import use_fake_gateway
from test_cognition import add, turn
from memhub.drafts import CANCELLED, DraftStore


def drafts_on(hub):
    hub.runtime.set_config("settings", {"drafts": {"enabled": True}})


def commits_since(hub, head):
    return hub.repository._git("rev-list", "--count", f"{head}..HEAD").stdout.strip()


@pytest.mark.asyncio
async def test_extraction_writes_drafts_and_leaves_formal_memories_and_git_alone(hub, two_agents, project_dir):
    a, b = two_agents
    drafts_on(hub)
    use_fake_gateway(hub, [{"memories": [add("项目支付方案使用 Polar", "支付就用 Polar 吧")]}])
    event = turn(hub, a, "支付就用 Polar 吧，它支持中国卖家", cwd=project_dir)
    head = hub.repository.head()
    assert await hub.process_pending() == 1
    assert hub.repository.list_memories() == []
    assert commits_since(hub, head) == "0"
    pending = hub.drafts.pending(kind="memory")
    assert [d.payload["content"] for d in pending] == ["项目支付方案使用 Polar"]
    assert pending[0].event_refs == [event.key] and pending[0].op == "add"
    assert event.key in hub.drafts.turn_keys(pending_only=True)
    assert hub.status()["unprocessed_turns"] == 0 and hub.status()["drafts"]["memory"] == 1


@pytest.mark.asyncio
async def test_draft_is_recalled_the_same_day_tagged_staged_and_raw_turn_not_repeated(hub, two_agents, project_dir):
    a, b = two_agents
    drafts_on(hub)
    use_fake_gateway(hub, [{"memories": [add("项目支付方案使用 Polar", "支付就用 Polar 吧")]}])
    turn(hub, a, "支付就用 Polar 吧，它支持中国卖家", cwd=project_dir)
    await hub.process_pending()
    result = hub.hook_recall(b, "other-session", "支付方案用的 Polar 吗", cwd=project_dir)
    assert "[阶段性·决定] 项目支付方案使用 Polar" in result["context"]
    assert "尚未整理" not in result["context"]
    assert result["memory_ids"] and result["memory_ids"][0].startswith("draft_")
    again = hub.hook_recall(b, "other-session", "支付方案用的 Polar 吗", cwd=project_dir)
    assert "Polar" not in again["context"]  # delivered once per session, like formal memories


@pytest.mark.asyncio
async def test_the_same_turn_extracted_again_adds_no_second_draft(hub, two_agents):
    a, _ = two_agents
    drafts_on(hub)
    fake = use_fake_gateway(hub, [{"memories": [add("用户偏好 pnpm", "我习惯用 pnpm")]}] * 2)
    event = turn(hub, a, "我习惯用 pnpm")
    await hub.process_pending()
    await hub.cognition.extract(event.event_id, event.revision)
    assert len(fake.calls) == 1
    assert len(hub.drafts.pending(kind="memory")) == 1


@pytest.mark.asyncio
async def test_later_turn_sees_todays_draft_and_updates_it_instead_of_repeating(hub, two_agents):
    a, _ = two_agents
    drafts_on(hub)
    fake = use_fake_gateway(hub, [{"memories": [add("用户偏好 pnpm 管理依赖", "依赖用 pnpm")]}, {"memories": []}])
    turn(hub, a, "依赖用 pnpm", index=0)
    await hub.process_pending()
    turn(hub, a, "pnpm 依赖锁文件要提交", session="s2", index=0)
    await hub.process_pending()
    known = fake.calls[1][1]["KNOWN_MEMORIES"]
    assert any(k.get("stage") == "draft" and "pnpm" in k["content"] for k in known)


async def formal_memory(hub, agent, content, quote, cwd=""):
    """A memory committed before drafts were turned on."""
    use_fake_gateway(hub, [{"memories": [add(content, quote)]}])
    turn(hub, agent, quote, cwd=cwd, session="seed")
    await hub.process_pending()
    memory = hub.repository.list_memories()[0]
    drafts_on(hub)
    return memory


def test_remember_keeps_the_raw_turn_in_git_and_the_memory_as_a_draft(hub, two_agents):
    a, b = two_agents
    drafts_on(hub)
    head = hub.repository.head()
    result = hub.remember(a, "用户对青霉素过敏", scope="user")
    assert hub.repository.list_memories() == []
    assert commits_since(hub, head) == "1"  # the explicit event, as evidence
    assert result["id"].startswith("cog_") or result["id"].startswith("batch_")
    assert "[阶段性·事实] 用户对青霉素过敏" in hub.hook_recall(b, "s", "青霉素过敏能用吗")["context"]


@pytest.mark.asyncio
async def test_correction_waits_for_the_night_and_marks_the_old_memory(hub, two_agents):
    a, b = two_agents
    memory = await formal_memory(hub, a, "生产数据库是 PostgreSQL", "生产数据库用 PostgreSQL")
    head = hub.repository.head()
    revision = hub.correct(memory.id, "生产数据库是 MySQL 8")
    assert revision.reason.startswith("待夜间确认")
    assert hub.repository.get_memory(memory.id).content == "生产数据库是 PostgreSQL"
    assert commits_since(hub, head) == "0"
    context = hub.hook_recall(b, "s", "生产数据库是 PostgreSQL 吗")["context"]
    assert "生产数据库是 PostgreSQL" in context
    assert "有待确认的纠正（改为：生产数据库是 MySQL 8）" in context


@pytest.mark.asyncio
async def test_forget_is_shown_as_pending_and_undo_withdraws_todays_correction(hub, two_agents):
    a, b = two_agents
    memory = await formal_memory(hub, a, "生产数据库是 PostgreSQL", "生产数据库用 PostgreSQL")
    hub.deprecate(memory.id)
    assert hub.repository.get_memory(memory.id).status.value == "active"
    assert "有待确认的纠正（用户要求弃用这条记忆）" in hub.hook_recall(b, "s1", "生产数据库是 PostgreSQL 吗")["context"]
    hub.undo(memory.id)
    assert hub.drafts.pending(kind="memory") == []
    context = hub.hook_recall(b, "s2", "生产数据库是 PostgreSQL 吗")["context"]
    assert "生产数据库是 PostgreSQL" in context and "有待确认" not in context


@pytest.mark.asyncio
async def test_forgetting_a_turn_cancels_its_drafts_at_once(hub, two_agents):
    a, b = two_agents
    drafts_on(hub)
    use_fake_gateway(hub, [{"memories": [add("用户偏好 pnpm", "我习惯用 pnpm")]}])
    event = turn(hub, a, "我习惯用 pnpm")
    await hub.process_pending()
    hub.deprecate_event(event.event_id)
    assert hub.drafts.pending() == []
    assert "pnpm" not in hub.hook_recall(b, "s", "我习惯用 pnpm 吗")["context"]


@pytest.mark.asyncio
async def test_drafted_turns_stay_handled_after_an_index_rebuild(hub, two_agents):
    a, _ = two_agents
    drafts_on(hub)
    use_fake_gateway(hub, [{"memories": []}])
    turn(hub, a, "随便聊聊")
    await hub.process_pending()
    hub.rebuild()
    assert hub.status()["unprocessed_turns"] == 0


def test_store_settles_and_cancels(tmp_path):
    from memhub.drafts import draft_for
    from memhub.models import Memory

    store = DraftStore(tmp_path / "drafts.db")
    memory = Memory(id="mem_x", content="用户偏好 pnpm", source_agent="a")
    draft = draft_for("b1", "memory", "explicit", memory.id, memory.model_dump(mode="json"), agent_id="a",
                      space="user/shared", event_refs=["evt_1@1"])
    store.add([draft], turn_keys=["evt_1@1"], batch_id="b1")
    store.add([draft], turn_keys=["evt_1@1"], batch_id="b1")
    assert len(store.pending()) == 1 and store.has_batch("b1")
    assert store.search("pnpm", ["user/shared"], 5)[0][0].id == draft.id
    assert store.search("pnpm", ["project/other"], 5) == []
    assert store.settle([draft.id], "night_1", ["evt_1@1"]) == 1
    assert store.pending() == [] and store.turn_keys(pending_only=True) == set()
    assert store.cancel_user_drafts("mem_x") == []
    store.close()


@pytest.mark.asyncio
async def test_lost_drafts_are_recovered_from_the_raw_turns_in_git(hub, two_agents):
    a, _ = two_agents
    drafts_on(hub)
    use_fake_gateway(hub, [{"memories": [add("用户偏好 pnpm", "我习惯用 pnpm")]}] * 2)
    turn(hub, a, "我习惯用 pnpm")
    await hub.process_pending()
    hub.remember(a, "用户对青霉素过敏", scope="user")
    hub.drafts.db.executescript("DELETE FROM drafts; DELETE FROM turns;")
    assert hub.recover_drafts() == {"extract": 1, "explicit": 1}
    await hub.process_pending()
    contents = sorted(d.payload["content"] for d in hub.drafts.pending(kind="memory"))
    assert contents == ["用户偏好 pnpm", "用户对青霉素过敏"]
    assert hub.recover_drafts() == {"extract": 0, "explicit": 0}


@pytest.mark.asyncio
async def test_nightly_understanding_settles_explicit_drafts_and_cancels_weak_extraction(hub, two_agents):
    a, b = two_agents
    drafts_on(hub)
    use_fake_gateway(hub, [
        {"memories": [add("Agent 喜欢写代码", "写代码挺好玩的")]},  # extraction: weak
    ])
    turn(hub, a, "写代码挺好玩的")
    await hub.process_pending()
    hub.remember(a, "用户对青霉素过敏", scope="user")
    pending_before = hub.drafts.pending(kind="memory")
    assert len(pending_before) == 2
    # Fake the night's decision
    hub.gateway.responses.append({
        "decisions": [
            {"id": pending_before[0].id, "decision": "cancel", "reason": "表述空泛"},
            {"id": pending_before[1].id, "decision": "settle", "reason": ""}
        ]
    })
    result = await hub.nightly_understanding()
    assert result["settled"] == 1 and result["cancelled"] == 1
    assert hub.drafts.pending(kind="memory") == []
    assert len(hub.repository.list_memories()) == 1
    assert hub.repository.list_memories()[0].content == "用户对青霉素过敏"

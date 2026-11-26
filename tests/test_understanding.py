"""Write-time understanding: inference, scene, domain, categories, and the category graph they build."""
from __future__ import annotations

import pytest

from conftest import use_fake_gateway
from memhub.models import Memory, MemoryStatus
from memhub.understanding import parse
from test_cognition import turn
from test_vectors import enable_fake_vectors

ALLERGY = {
    "op": "add", "type": "fact", "scope": "user", "content": "用户对青霉素过敏", "epistemic": "explicit",
    "evidence": [{"role": "user", "quote": "我对青霉素过敏"}],
    "inference": "用药需避开青霉素类", "applies_when": "问某种药能不能吃、看病开药时", "domain": "健康用药",
    "categories": ["青霉素类", "抗生素", "药物"], "category_members": ["阿莫西林", "氨苄西林"],
}
SPACES = ["user/shared"]
RECALLABLE = ["active", "disputed", "review"]


def test_parse_bounds_and_cleans_what_the_model_proposes():
    raw = {"inference": "  用药  需避开青霉素类 ", "applies_when": "用户日常生活中", "domain": "医学",
           "categories": ["青霉素类", "青霉素类", "x", "抗生素", "药物", "物质"],
           "category_members": ["阿莫西林", "青霉素类", *[f"药{i}号" for i in range(10)]]}
    understood = parse(raw)
    assert understood["inference"] == "用药 需避开青霉素类"
    assert understood["applies_when"] == ""  # fits every question, so dropped
    assert understood["domain"] == "其他"  # not in the list
    assert understood["categories"] == ["青霉素类", "抗生素", "药物"]
    assert understood["category_members"][0] == "阿莫西林" and "青霉素类" not in understood["category_members"]
    assert len(understood["category_members"]) == 6


def test_parse_leaves_out_fields_the_model_did_not_send():
    assert parse({"content": "x"}) == {}
    assert parse({"categories": [], "category_members": ["阿莫西林"]}) == {"categories": [], "category_members": []}


def test_memory_without_understanding_keeps_its_searchable_text():
    plain = Memory(id="m", content="用户偏好 pnpm", keywords=["pnpm"], source_agent="a")
    assert plain.searchable_text() == "用户偏好 pnpm  pnpm"  # unchanged, so cached vectors stay valid
    understood = plain.model_copy(update={"inference": "装依赖用 pnpm", "categories": ["包管理器"],
                                          "category_members": ["yarn"], "applies_when": "装依赖时"})
    text = understood.searchable_text()
    assert "装依赖用 pnpm" in text and "包管理器" in text
    assert "yarn" not in text and "装依赖时" not in text  # guessed members and scenes stay out of the words


@pytest.mark.asyncio
async def test_extraction_stores_understanding_and_files_the_memory_in_the_category_graph(hub, two_agents):
    a, _ = two_agents
    fake = use_fake_gateway(hub, [{"memories": [ALLERGY]}])
    turn(hub, a, "我对青霉素过敏")
    await hub.process_pending()
    memory = hub.repository.list_memories()[0]
    assert (memory.inference, memory.domain, memory.categories) == ("用药需避开青霉素类", "健康用药", ["青霉素类", "抗生素", "药物"])
    assert memory.category_members == ["阿莫西林", "氨苄西林"]
    assert fake.calls[0][1]["KNOWN_CATEGORIES"] == []

    # A member names the category it belongs to, and the walk up the tree reaches broader ones.
    found = hub.index.memories_in_categories(["阿莫西林"], SPACES, RECALLABLE)
    assert [(r["memory"].id, r["category"], r["hops"]) for r in found] == [(memory.id, "青霉素类", 1)]
    assert hub.index.memories_in_categories(["抗生素"], SPACES, RECALLABLE)[0]["rank"] == 1
    assert hub.index.memories_in_categories(["头孢"], SPACES, RECALLABLE) == []
    assert hub.index.categories_in(SPACES, RECALLABLE) == {"青霉素类": 1, "抗生素": 1, "药物": 1}


@pytest.mark.asyncio
async def test_later_extractions_are_shown_existing_categories_the_turn_mentions_first(hub, two_agents):
    a, _ = two_agents
    use_fake_gateway(hub, [{"memories": [ALLERGY]}])
    turn(hub, a, "我对青霉素过敏", index=0)
    await hub.process_pending()
    fake = use_fake_gateway(hub, [{"memories": []}])
    turn(hub, a, "抗生素还有哪些要注意", index=1)
    await hub.process_pending()
    assert fake.calls[0][1]["KNOWN_CATEGORIES"][0] == "抗生素"


@pytest.mark.asyncio
async def test_a_retired_memory_takes_its_taxonomy_with_it(hub, two_agents):
    a, _ = two_agents
    use_fake_gateway(hub, [{"memories": [ALLERGY]}])
    turn(hub, a, "我对青霉素过敏")
    await hub.process_pending()
    memory = hub.repository.list_memories()[0]
    hub.cognition.deprecate(memory.id, a)
    assert hub.repository.get_memory(memory.id).status == MemoryStatus.deprecated
    assert hub.index.memories_in_categories(["阿莫西林"], SPACES, [s.value for s in MemoryStatus]) == []
    hub.rebuild()
    assert hub.index.memories_in_categories(["阿莫西林"], SPACES, [s.value for s in MemoryStatus]) == []


@pytest.mark.asyncio
async def test_repeating_a_memory_fills_in_missing_understanding_without_replacing_it(hub, two_agents):
    a, _ = two_agents
    bare = {k: v for k, v in ALLERGY.items() if k not in ("inference", "applies_when", "domain", "categories", "category_members")}
    use_fake_gateway(hub, [{"memories": [bare]}])
    turn(hub, a, "我对青霉素过敏", index=0)
    await hub.process_pending()
    assert hub.repository.list_memories()[0].categories == []
    use_fake_gateway(hub, [{"memories": [{**ALLERGY, "evidence": [{"role": "user", "quote": "青霉素过敏"}]}]}])
    turn(hub, a, "再说一次，青霉素过敏", index=1)
    await hub.process_pending()
    memory = hub.repository.list_memories()[0]
    assert memory.categories == ["青霉素类", "抗生素", "药物"] and memory.inference == "用药需避开青霉素类"
    assert len(memory.evidence) == 2


@pytest.mark.asyncio
async def test_the_scene_is_embedded_on_its_own(hub, two_agents):
    a, _ = two_agents
    calls = enable_fake_vectors(hub)
    use_fake_gateway(hub, [{"memories": [ALLERGY]}])
    turn(hub, a, "我对青霉素过敏")
    await hub.process_pending()
    assert hub.embed_backfill() == 2
    assert ALLERGY["applies_when"] in calls
    assert hub.embed_backfill() == 0


def _bare(hub, agent, content: str):
    hub.cognition.remember(agent, content, "user/shared")
    return next(m for m in hub.repository.list_memories() if m.content == content)


@pytest.mark.asyncio
async def test_existing_memories_get_understanding_without_their_content_changing(hub, two_agents):
    from memhub.backfill import understand_existing
    a, _ = two_agents
    memory = _bare(hub, a, "用户对青霉素过敏")
    fake = use_fake_gateway(hub, [{"items": [{"id": memory.id, **{k: ALLERGY[k] for k in (
        "inference", "applies_when", "domain", "categories", "category_members")}}]}])
    result = await understand_existing(hub)
    assert (result["understood"], result["remaining"]) == (1, 0)
    assert fake.calls[0][1]["MEMORIES"][0]["content"] == "用户对青霉素过敏"
    updated = hub.repository.get_memory(memory.id)
    assert updated.content == memory.content and updated.revision == memory.revision + 1
    assert updated.updated_at == memory.updated_at  # annotating an old memory does not make it recent
    assert updated.categories == ["青霉素类", "抗生素", "药物"]
    assert hub.index.memories_in_categories(["阿莫西林"], SPACES, RECALLABLE)[0]["memory"].id == memory.id
    assert hub.repository.list_revisions(memory.id)[-1].reason == "补做理解"


@pytest.mark.asyncio
async def test_a_memory_the_model_skipped_stays_pending_and_one_it_could_not_place_is_filed_as_other(hub, two_agents):
    from memhub.backfill import pending, understand_existing
    a, _ = two_agents
    placed, skipped = _bare(hub, a, "用户喜欢安静"), _bare(hub, a, "用户住在杭州")
    use_fake_gateway(hub, [{"items": [{"id": placed.id, "domain": "不存在的领域"}, {"id": "mem_unknown", "domain": "饮食"}]}])
    result = await understand_existing(hub)
    assert result["understood"] == 1
    assert hub.repository.get_memory(placed.id).domain == "其他"
    assert [m.id for m in pending(hub)] == [skipped.id]


@pytest.mark.asyncio
async def test_a_failed_batch_is_reported_and_retried_next_time(hub, two_agents):
    from memhub.backfill import understand_existing
    a, _ = two_agents
    memory = _bare(hub, a, "用户对青霉素过敏")
    fake = use_fake_gateway(hub, [])

    async def boom(purpose, system, payload):
        raise RuntimeError("provider down")
    fake.generate_json = boom
    result = await understand_existing(hub)
    assert result["understood"] == 0 and result["failed_batches"][0]["ids"] == [memory.id]
    assert result["remaining"] == 1


@pytest.mark.asyncio
async def test_a_memory_changed_while_the_model_was_thinking_is_left_alone(hub, two_agents):
    from memhub.backfill import understand_existing
    a, _ = two_agents
    memory = _bare(hub, a, "用户对青霉素过敏")
    fake = use_fake_gateway(hub, [])

    async def meanwhile(purpose, system, payload):
        hub.cognition.revise(memory.id, a, "用户纠正", content="用户对青霉素和头孢都过敏")
        return {"items": [{"id": memory.id, "domain": "健康用药", "categories": ["青霉素类"]}]}
    fake.generate_json = meanwhile
    assert (await understand_existing(hub))["understood"] == 0
    assert hub.repository.get_memory(memory.id).categories == []


@pytest.mark.asyncio
async def test_agent_records_are_not_sent_for_understanding(hub, two_agents):
    from memhub.backfill import pending
    from memhub.models import Claim
    a, _ = two_agents
    memory = _bare(hub, a, "Agent 已修复登录按钮")
    with hub.repository.transaction():
        hub.repository.put_memory(memory.model_copy(update={"claim": Claim.agent_action}))
    assert pending(hub) == []

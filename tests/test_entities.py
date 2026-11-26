from __future__ import annotations

import pytest

from conftest import use_fake_gateway
from memhub.entities import link
from memhub.models import Entity, SourceEvent, utcnow


def test_link_prefers_longer_names_and_whole_latin_words():
    entities = [Entity(id="e1", name="支付服务"), Entity(id="e2", name="支付"), Entity(id="e3", name="api"),
                Entity(id="e4", name="Polar", aliases=["收款平台"])]
    assert link("支付服务挂了", entities) == ["e1"]
    assert link("rapid polar test", entities) == ["e4"]
    assert link("收款平台和 API 都要改", entities) == ["e4"]  # "api" is a stop name


def proposal(content: str, quote: str, entities: list[dict]) -> dict:
    return {"op": "add", "type": "fact", "scope": "user", "content": content, "epistemic": "explicit",
            "evidence": [{"role": "user", "quote": quote}], "entities": entities}


@pytest.mark.asyncio
async def test_extracted_entities_link_memories_for_graph_recall(hub, two_agents):
    a, b = two_agents
    turn = "我们的收款平台 Polar 只支持美元结算"
    use_fake_gateway(hub, [{"memories": [proposal("收款只能用美元结算", "只支持美元结算", [
        {"name": "Polar", "type": "tool", "aliases": ["收款平台"]},
        {"name": "Stripe", "type": "tool"},  # not in the turn: never created
    ])]}])
    hub.cognition.ingest_many([SourceEvent(event_id="evt_e1", agent_id=a, session_id="s", occurred_at=utcnow(),
                                           user_text=turn)], author=a)
    await hub.process_pending()
    entities = hub.repository.list_entities()
    assert [e.name for e in entities] == ["Polar"] and entities[0].aliases == ["收款平台"]
    assert (hub.repository.root / "entities" / f"{entities[0].id}.json").exists()
    memory = hub.repository.list_memories()[0]
    assert memory.entities == [entities[0].id]
    # No word of the question is in the memory; the entity leads to it.
    hits = hub.recaller.search("Polar 最近怎么样", hub.spaces_for(b))
    assert hits and hits[0].memory.id == memory.id and "graph" in hits[0].reasons


@pytest.mark.asyncio
async def test_same_name_resolves_to_the_existing_entity(hub, two_agents):
    a, _ = two_agents
    use_fake_gateway(hub, [
        {"memories": [proposal("支付用 Polar", "支付用 Polar", [{"name": "Polar", "type": "tool"}])]},
        {"memories": [proposal("Polar 后台叫 polar.sh", "后台是 polar.sh", [{"name": "polar", "type": "tool", "aliases": ["polar.sh"]}])]},
    ])
    for i, text in enumerate(["支付用 Polar", "polar 的后台是 polar.sh"]):
        hub.cognition.ingest_many([SourceEvent(event_id=f"evt_r{i}", agent_id=a, session_id="s", turn_index=i,
                                               occurred_at=utcnow(), user_text=text)], author=a)
        await hub.process_pending()
    entities = hub.repository.list_entities()
    assert len(entities) == 1 and entities[0].aliases == ["polar.sh"]
    assert all(m.entities == [entities[0].id] for m in hub.repository.list_memories())


@pytest.mark.asyncio
async def test_graph_node_size_stats_count_conversations_and_auto_recalls(hub):
    a = hub.register_agent("claude-code", "claude")["agent_id"]
    use_fake_gateway(hub, [
        {"memories": [proposal("支付用 Polar", "支付用 Polar", [{"name": "Polar", "type": "tool"}])]},
        {"memories": [proposal("Polar 支持美元", "Polar 支持美元", [{"name": "Polar", "type": "tool"}])]},
    ])
    hub.cognition.ingest_many([
        SourceEvent(event_id=f"evt_size{i}", agent_id=a, session_id=f"session-{i}", occurred_at=utcnow(),
                    user_text=("支付用 Polar", "Polar 支持美元")[i])
        for i in range(2)
    ], author=a)
    await hub.process_pending()
    memory_ids = [m.id for m in hub.repository.list_memories()]
    hub.runtime.log_delivery(a, "session-1", "问题", memory_ids, "recall-v2")
    hub.runtime.log_delivery(a, "session-1", "问题", memory_ids, "manual")
    data = hub.memory_graph()
    polar = next(n for n in data["nodes"] if n["kind"] == "entity" and n["label"] == "Polar")
    assert polar["stats"]["conversations_all"] == 2
    assert polar["stats"]["conversations_90d"] == 2
    assert polar["stats"]["memories"] == 2
    # Only automatic Agent recalls count; the manual delivery is ignored.
    assert polar["stats"]["recalls_all"] == 1
    assert polar["stats"]["recalls_90d"] == 1
    assert polar["stats"]["recalls_30d"] == 1

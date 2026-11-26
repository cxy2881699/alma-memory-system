"""Runs against a real, disposable Neo4j (its data is wiped):

    MEMHUB_TEST_NEO4J_URI=bolt://127.0.0.1:7687 MEMHUB_TEST_NEO4J_PASSWORD=... pytest tests/test_graph.py
"""
from __future__ import annotations

import os

import pytest

from conftest import use_fake_gateway
from memhub.hub import MemoryHub
from memhub.models import SourceEvent, utcnow
from memhub.runtime import RuntimeStore
from test_entities import proposal
from test_vectors import enable_fake_vectors

URI = os.environ.get("MEMHUB_TEST_NEO4J_URI", "")
pytestmark = pytest.mark.skipif(not URI, reason="needs MEMHUB_TEST_NEO4J_URI (a disposable Neo4j)")


@pytest.fixture
def graph_hub(tmp_path):
    from neo4j import GraphDatabase

    password = os.environ.get("MEMHUB_TEST_NEO4J_PASSWORD", "")
    with GraphDatabase.driver(URI, auth=("neo4j", password)) as driver:
        driver.execute_query("MATCH (n) DETACH DELETE n")
        driver.execute_query("DROP INDEX memory_vec IF EXISTS")
    home = tmp_path / "home"
    home.mkdir()
    runtime = RuntimeStore(home / "runtime.db")
    runtime.set_config("neo4j", {"mode": "external", "uri": URI, "user": "neo4j", "database": "neo4j"})
    runtime.set_secret("neo4j:password", password)
    runtime.set_config("settings", {"embedding": {"dimensions": 3}})
    runtime.close()
    os_home = tmp_path / "os"
    os_home.mkdir()
    hub = MemoryHub(home, os_home=os_home)
    hub.initialize()
    assert hub.index.graph
    yield hub
    hub.close()


def test_memory_lifecycle_in_neo4j(graph_hub):
    hub = graph_hub
    a = hub.register_agent("claude-code", "claude")["agent_id"]
    b = hub.register_agent("codex", "codex")["agent_id"]
    memory_id = hub.remember(a, "图库记忆：支付用 Polar", scope="user")["memory_ids"][0]
    hub.remember(a, "PRIVATEGRAPHTOKEN", space=f"agent/{a}/private")
    assert hub.recall(b, "支付用哪家")["items"][0]["memory"]["id"] == memory_id
    assert not hub.recall(b, "PRIVATEGRAPHTOKEN")["items"]
    hub.deprecate(memory_id)
    assert not hub.recall(b, "支付 Polar")["items"]
    hub.undo(memory_id)
    hub.rebuild()
    assert hub.recall(b, "支付 Polar")["items"]
    assert hub.db_status()["in_sync"]


@pytest.mark.asyncio
async def test_entities_and_vectors_in_neo4j(graph_hub):
    hub = graph_hub
    a = hub.register_agent("claude-code", "claude")["agent_id"]
    b = hub.register_agent("codex", "codex")["agent_id"]
    use_fake_gateway(hub, [{"memories": [proposal("收款只能用美元结算", "只支持美元结算", [
        {"name": "Polar", "type": "tool", "aliases": ["收款平台"]}])]}])
    hub.cognition.ingest_many([SourceEvent(event_id="evt_g1", agent_id=a, session_id="s", occurred_at=utcnow(),
                                           user_text="我们的收款平台 Polar 只支持美元结算")], author=a)
    await hub.process_pending()
    hits = hub.recaller.search("Polar 最近怎么样", hub.spaces_for(b))
    assert hits and "graph" in hits[0].reasons

    calls = enable_fake_vectors(hub)
    hub.index.ensure_vector_index(hub.embedder.model_id(), 3)
    assert hub.embed_backfill() == 1 and hub.index.vector_count() == 1
    vector = hub._vector_for_text("payment provider?")
    assert any("vector" in h.reasons for h in hub.recaller.search("payment provider?", hub.spaces_for(b), vector=vector))
    before = len(calls)
    hub.rebuild()
    assert hub.index.vector_count() == 0
    assert hub.embed_backfill() == 0 and len(calls) == before and hub.index.vector_count() == 1


def test_episodes_relations_and_timeline_live_in_the_graph(graph_hub):
    from test_structure import say

    hub = graph_hub
    a = hub.register_agent("claude-code", "claude")["agent_id"]
    say(hub, a, 1, "首页由张伟负责，开始首页改版", [("张伟负责首页", "首页由张伟负责", ["张伟", "首页"])],
        {"op": "new", "title": "首页改版", "step": {"kind": "goal", "text": "开始首页改版", "quote": "开始首页改版"}},
        [("张伟", "负责", "首页", False, "首页由张伟负责")])
    episode = hub.repository.list_episodes()[0]
    say(hub, a, 2, "首页改版上线了", episode={"op": "continue", "target_id": episode.id, "status": "succeeded",
        "step": {"kind": "result", "text": "上线", "quote": "首页改版上线了"}})
    say(hub, a, 3, "下一个任务：首页性能优化", episode={"op": "new", "title": "首页性能优化",
        "step": {"kind": "goal", "text": "优化性能", "quote": "首页性能优化"}})

    def count(query):
        return hub.index._run(query)[0]["n"]

    for _ in range(2):  # incremental writes, then a full rebuild from Git
        assert count("MATCH (:Episode)-[r:INCLUDES]->(:Event) RETURN count(r) AS n") == 3
        assert count("MATCH (:Episode)-[r:LEARNED]->(:Memory) RETURN count(r) AS n") == 1
        assert count("MATCH (:Episode)-[r:PRECEDES]->(:Episode) RETURN count(r) AS n") == 1
        assert count("MATCH (:Entity)-[r:RELATES {predicate: '负责'}]->(:Entity) RETURN count(r) AS n") == 1
        assert count("MATCH (:Event)-[r:NEXT]->(:Event) RETURN count(r) AS n") == 2
        hub.rebuild()
    assert "[经历·已解决] 首页改版" in hub.hook_recall(a, "s9", "首页改版当时怎么做的")["context"]


def test_lagging_graph_catches_up_from_git(graph_hub):
    hub = graph_hub
    a = hub.register_agent("claude-code", "claude")["agent_id"]
    hub.remember(a, "追赶测试：部署用 Fly.io", scope="user")
    hub.index.set_watermark("stale")
    generation = hub.index.generation
    hub.initialize()
    assert hub.index.generation != generation and hub.db_status()["in_sync"]
    assert hub.recall(a, "部署 Fly.io")["items"]


@pytest.mark.asyncio
async def test_categories_and_taxonomy_match_the_embedded_index(graph_hub):
    from test_understanding import ALLERGY, RECALLABLE, SPACES

    hub = graph_hub
    a = hub.register_agent("claude-code", "claude")["agent_id"]
    use_fake_gateway(hub, [{"memories": [ALLERGY]}])
    event = SourceEvent(event_id="evt_cat1", agent_id=a, session_id="s", occurred_at=utcnow(), user_text="我对青霉素过敏")
    hub.cognition.ingest_many([event], author=a)
    await hub.process_pending()
    memory = hub.repository.list_memories()[0]
    found = hub.index.memories_in_categories(["阿莫西林"], SPACES, RECALLABLE)
    assert [(r["memory"].id, r["category"], r["hops"], r["rank"]) for r in found] == [(memory.id, "青霉素类", 1, 0)]
    assert hub.index.categories_in(SPACES, RECALLABLE) == {"青霉素类": 1, "抗生素": 1, "药物": 1}
    hub.rebuild()
    assert len(hub.index.memories_in_categories(["抗生素"], SPACES, RECALLABLE)) == 1
    hub.deprecate(memory.id)
    assert hub.index.memories_in_categories(["阿莫西林"], SPACES, ["deprecated"]) == []

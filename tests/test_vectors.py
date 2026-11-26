from __future__ import annotations

import time

import pytest

from memhub.embeddings import _normalize


def enable_fake_vectors(hub, delay: float = 0.0):
    """Topic vectors: anything about payments points one way, everything else another."""
    hub.runtime.set_config("model_providers", [{"id": "fake", "api_type": "openai", "base_url": "http://127.0.0.1:9/v1", "model": "chat"}])
    hub.runtime.set_config("model_purposes", {"embedding": {"provider_id": "fake", "model": "fake-embedding"}})
    calls = []

    def embed(text, timeout=None):
        key = hub.embedder.key(text)
        cached = hub.vectors.get(key)
        if cached is not None:
            return cached
        calls.append(text)
        if delay and "Polar" not in text:
            time.sleep(delay)
        payment = any(word in text for word in ("支付", "收款", "Polar", "payment"))
        vector = _normalize([1.0, 0.1, 0.0] if payment else [0.0, 0.1, 1.0])
        hub.vectors.put(key, vector)
        return vector

    hub.embedder.embed = embed
    return calls


def test_paraphrase_without_shared_words_is_recalled_by_vector(hub, two_agents):
    a, b = two_agents
    enable_fake_vectors(hub)
    hub.remember(a, "支付方案使用 Polar", scope="user")
    assert hub.embed_backfill() == 1
    assert hub.embed_backfill() == 0  # cached, never paid twice
    result = hub.hook_recall(b, "s1", "收款平台选的谁")
    assert "Polar" in result["context"]
    assert hub.hook_recall(b, "s2", "帮我写个排序函数")["context"] == ""
    assert hub.status()["embedding"]["vectors"] >= 1


def test_vectors_survive_index_rebuild_without_new_calls(hub, two_agents):
    a, b = two_agents
    calls = enable_fake_vectors(hub)
    hub.remember(a, "支付方案使用 Polar", scope="user")
    hub.embed_backfill()
    before = len(calls)
    hub.rebuild()
    assert hub.embed_backfill() == 0 and len(calls) == before
    assert hub.recall(b, "收款平台选的谁")["items"]


def test_slow_query_vector_is_delivered_at_the_next_tool_call(hub, two_agents):
    a, b = two_agents
    enable_fake_vectors(hub, delay=2.5)  # clearly longer than embedding.wait_seconds (1.2)
    hub.remember(a, "支付方案使用 Polar", scope="user")
    hub.embed_backfill()
    first = hub.hook_recall(b, "slow", "收款平台选的谁")
    assert first["context"] == ""  # the vector was not ready within wait_seconds
    deadline = time.time() + 8
    delivered = ""
    while time.time() < deadline and not delivered:
        time.sleep(0.2)
        delivered = hub.hook_mid(b, "slow")["context"]
    assert "Polar" in delivered
    assert hub.hook_mid(b, "slow")["context"] == ""


@pytest.mark.asyncio
async def test_extraction_sees_paraphrased_known_memories(hub, two_agents):
    from conftest import use_fake_gateway
    from memhub.models import SourceEvent, utcnow

    a, _ = two_agents
    hub.remember(a, "支付方案使用 Polar", scope="user")
    fake = use_fake_gateway(hub, [{"memories": []}])
    enable_fake_vectors(hub)
    hub.embed_backfill()
    hub.cognition.ingest_many([SourceEvent(event_id="evt_v", agent_id=a, session_id="s", occurred_at=utcnow(),
                                           user_text="收款平台还是那个吗")], author=a)
    await hub.process_pending()
    known = fake.calls[0][1]["KNOWN_MEMORIES"]
    assert any("Polar" in m["content"] for m in known)


def audit_kinds(hub) -> list[str]:
    return [row["kind"] for row in hub.runtime.db.execute("SELECT kind FROM events_log")]


def test_vector_timeout_is_audited(hub, two_agents):
    _, b = two_agents
    enable_fake_vectors(hub, delay=1.6)
    hub.hook_recall(b, "slow", "收款平台选的谁")
    assert "recall.vector_timeout" in audit_kinds(hub)


def test_vector_degraded_only_when_configured_but_held_back(hub, two_agents, project_dir):
    import json
    from pathlib import Path

    _, b = two_agents
    hub.hook_recall(b, "s0", "收款平台选的谁")
    assert "recall.vector_degraded" not in audit_kinds(hub)  # no embedding configured: nothing to report
    enable_fake_vectors(hub)
    hub.hook_recall(b, "s1", "收款平台选的谁")
    assert "recall.vector_degraded" not in audit_kinds(hub)  # network mode: not degraded
    (Path(project_dir) / ".agent-memory.json").write_text(json.dumps({"embedding": "skip"}))
    hub.hook_recall(b, "s2", "收款平台选的谁", cwd=project_dir)
    assert "recall.vector_degraded" in audit_kinds(hub)

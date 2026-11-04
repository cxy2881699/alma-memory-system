from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from conftest import FakeGateway, use_fake_gateway
from memhub.cognitive import memory_id_for
from memhub.models import Evidence, Memory, MemoryStatus, Relation, SourceEvent, stable_id, utcnow


class RoutedFakeGateway(FakeGateway):
    def __init__(self, responses: list[Any] | None = None, base_url: str = "http://127.0.0.1:11434/v1",
                 api_type: str = "openai"):
        super().__init__(responses)
        self.base_url = base_url
        self.api_type = api_type

    def _route(self, purpose: str):
        return SimpleNamespace(provider=SimpleNamespace(api_type=self.api_type, base_url=self.base_url))


def put_memory(hub, content: str, *, memory_id: str | None = None, sync_remote: bool = True,
               status: MemoryStatus = MemoryStatus.active, derived_from: list[str] | None = None,
               layer: str = "memory", space: str = "user/shared") -> Memory:
    memory = Memory(
        id=memory_id or memory_id_for(space, content), content=content, space=space,
        source_agent="test@device", sync_remote=sync_remote, status=status,
        derived_from=derived_from or [], layer=layer,
    )
    hub.repository.put_memory(memory)
    hub.index.upsert_memory(memory)
    return memory


def local_event(hub, agent: str, text: str) -> SourceEvent:
    event = SourceEvent(
        event_id=stable_id("evt", agent, "private", text), agent_id=agent, session_id="private",
        occurred_at=utcnow(), user_text=text, privacy_mode="local_only",
    )
    hub.cognition.ingest_many([event], author=agent, commit=False)
    return event


@pytest.mark.asyncio
async def test_remote_consolidation_excludes_private_memories_and_related_hits(hub):
    public = [put_memory(hub, f"public deployment fact {i}") for i in range(2)]
    private = [put_memory(hub, f"private deployment secret {i}", sync_remote=False) for i in range(2)]
    fake = use_fake_gateway(hub, [{}])  # No _route method: treated as remote, never as local.

    result = await hub.consolidate()

    assert result["status"] == "ok" and result["spaces"] == 1
    assert len(fake.calls) == 1
    ids = {item["id"] for item in fake.calls[0][1]["MEMORIES"]}
    assert ids == {memory.id for memory in public}
    assert not ids.intersection(memory.id for memory in private)
    assert "private deployment secret" not in json.dumps(fake.calls[0][1])


@pytest.mark.asyncio
async def test_local_consolidation_does_not_mix_public_and_private_pools(hub):
    public = [put_memory(hub, f"public local fact {i}") for i in range(2)]
    private = [put_memory(hub, f"private local fact {i}", sync_remote=False) for i in range(2)]
    fake = RoutedFakeGateway([{}, {}])
    hub.gateway = hub.cognition.gateway = fake

    result = await hub.consolidate()

    assert result["status"] == "ok" and result["spaces"] == 2
    batches = [{item["id"] for item in payload["MEMORIES"]} for _, payload in fake.calls]
    assert {frozenset(batch) for batch in batches} == {
        frozenset(memory.id for memory in public), frozenset(memory.id for memory in private),
    }


@pytest.mark.parametrize("operation", ["support", "update", "same"])
def test_local_only_merges_move_memory_and_all_revisions_private(hub, operation):
    agent = hub.local_agent()
    original = "shared deployment preference"
    memory_id = hub.remember(agent, original, scope="user")["memory_ids"][0]
    existing = hub.repository.get_memory(memory_id)
    event = local_event(hub, agent, f"private evidence for {operation}")
    proposal = {
        "op": "add" if operation == "same" else operation,
        "target_id": memory_id,
        "content": original if operation != "update" else "private updated deployment preference",
        "scope": "user", "type": "preference",
        "evidence": [{"role": "user", "quote": event.user_text}],
    }

    hub.cognition.apply_extraction(event, [proposal], {memory_id: existing}, "local/test")

    stored = hub.repository.get_memory(memory_id)
    assert stored is not None and not stored.sync_remote
    assert stored.evidence[-1].quote == event.user_text
    if operation == "update":
        assert stored.content == "private updated deployment preference"
    assert not (hub.repository.root / "memories" / f"{memory_id}.json").exists()
    assert not (hub.repository.root / "revisions" / memory_id).exists()
    assert (hub.repository.root / "private_memories" / f"{memory_id}.json").exists()
    assert len(list((hub.repository.root / "private_revisions" / memory_id).glob("*.json"))) == 2
    assert hub.repository.list_revisions(memory_id)[-1].memory.sync_remote is False


def test_explicit_remember_and_correct_redact_memory_and_evidence(hub):
    agent = hub.local_agent()
    secret = "sk-live-123456789012345678"
    memory_id = hub.remember(agent, f"deployment token {secret}", scope="user")["memory_ids"][0]

    stored = hub.repository.get_memory(memory_id)
    assert stored.content == "deployment token [REDACTED]"
    assert stored.evidence[0].quote == "deployment token [REDACTED]"

    hub.correct(memory_id, f"replacement token {secret}", actor=agent, base_revision=stored.revision)
    corrected = hub.repository.get_memory(memory_id)
    assert corrected.content == "replacement token [REDACTED]"
    for path in hub.repository.root.rglob("*.json"):
        assert secret not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("base_url,expected", [
    ("http://127.0.0.1:11434/v1", True),
    ("https://localhost/v1", True),
    ("http://[::1]:11434/v1", True),
    ("http://localhost.example.com/v1", False),
    ("http://127.0.0.1.example.com/v1", False),
    ("http://localhost@remote.example.com/v1", False),
    ("http://user@localhost/v1", False),
    ("file://localhost/tmp/model", False),
])
def test_local_model_guard_requires_an_exact_loopback_url_host(hub, base_url, expected):
    gateway = RoutedFakeGateway(base_url=base_url)
    hub.cognition.gateway = gateway
    assert hub.cognition._model_is_local("consolidate") is expected


@pytest.mark.asyncio
async def test_consolidation_skips_staged_changes_after_a_revision_conflict(hub):
    keep = put_memory(hub, "first copy")
    duplicate = put_memory(hub, "duplicate copy")

    class ConcurrentGateway(FakeGateway):
        async def generate_json(self, purpose: str, system: str, payload: Any) -> Any:
            self.calls.append((purpose, payload))
            hub.cognition.revise(keep.id, "agent@device", "concurrent correction",
                                 content="concurrent newer revision", base_revision=keep.revision)
            return {"merges": [{"keep_id": keep.id, "duplicate_ids": [duplicate.id],
                                "content": "stale merged copy"}]}

    hub.gateway = hub.cognition.gateway = ConcurrentGateway()
    result = await hub.consolidate()

    assert result["summary"] == {}
    assert hub.repository.get_memory(keep.id).content == "concurrent newer revision"
    assert hub.repository.get_memory(keep.id).revision == keep.revision + 1
    assert hub.repository.get_memory(duplicate.id).status == MemoryStatus.active


@pytest.mark.asyncio
async def test_core_merge_unions_deduplicated_derived_from_lineage(hub):
    keep = put_memory(hub, "core keep", derived_from=["root-a", "shared-root"], layer="core")
    duplicate = put_memory(hub, "core duplicate", derived_from=["root-b", "shared-root"], layer="core")
    use_fake_gateway(hub, [{
        "merges": [{"keep_id": keep.id, "duplicate_ids": [duplicate.id], "content": "merged core"}],
    }])

    await hub.consolidate()

    assert hub.repository.get_memory(keep.id).derived_from == ["root-a", "shared-root", "root-b"]


def test_deprecation_cascade_traverses_beyond_three_levels(hub):
    root = put_memory(hub, "root")
    previous = root
    chain = []
    for index in range(6):
        previous = put_memory(hub, f"dependent {index}", memory_id=f"core-{index}",
                              derived_from=[previous.id], layer="core")
        chain.append(previous)

    hub.deprecate(root.id, actor="agent@device")

    assert all(hub.repository.get_memory(memory.id).status == MemoryStatus.deprecated for memory in chain)


@pytest.mark.asyncio
async def test_consolidation_review_deprecation_cascades_to_dependents(hub):
    root = put_memory(hub, "review root", status=MemoryStatus.review)
    dependent = put_memory(hub, "review dependent", derived_from=[root.id], layer="core")
    use_fake_gateway(hub, [{
        "reviews": [{"id": root.id, "decision": "deprecate", "reason": "source is no longer valid"}],
    }])

    await hub.consolidate()

    assert hub.repository.get_memory(root.id).status == MemoryStatus.deprecated
    assert hub.repository.get_memory(dependent.id).status == MemoryStatus.deprecated


def test_local_only_event_deprecation_metadata_and_commit_stay_private(hub):
    agent = hub.local_agent()
    event = local_event(hub, agent, "private source text")
    memory = Memory(
        id=memory_id_for(event.space, "private derived memory"), content="private derived memory",
        source_agent=agent, sync_remote=False,
        evidence=[Evidence(event_id=event.event_id, revision=event.revision, quote=event.user_text)],
        relations=[Relation(type="derived_from", target_id=event.event_id)],
    )
    hub.repository.put_memory(memory)
    hub.index.upsert_memory(memory)

    hub.cognition.deprecate_event(event.event_id, agent, "private deprecation reason")

    assert not (hub.repository.root / "deprecations" / "events" / f"{event.event_id}.json").exists()
    metadata = hub.repository.root / "private_events" / "deprecations" / f"{event.event_id}.json"
    assert json.loads(metadata.read_text(encoding="utf-8"))["reason"] == "private deprecation reason"
    assert event.event_id in hub.cognition._deprecated_events()
    assert hub.repository.get_memory(memory.id).status == MemoryStatus.deprecated
    public_commits = list((hub.repository.root / "commits").glob("*.json"))
    assert not any(memory.id in path.read_text(encoding="utf-8") for path in public_commits)
    assert any(memory.id in path.read_text(encoding="utf-8") for path in
               (hub.repository.root / "private_commits").glob("*.json"))

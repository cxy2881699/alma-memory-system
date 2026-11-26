"""Recall through write-time understanding: categories, scenes and error signatures."""
from __future__ import annotations

import pytest

from conftest import use_fake_gateway
from memhub.understood_routes import category_hits, error_signatures, mentioned, scene_bar
from test_cognition import turn
from test_understanding import ALLERGY
from test_vectors import _normalize


async def _allergy(hub, agent):
    use_fake_gateway(hub, [{"memories": [ALLERGY]}])
    turn(hub, agent, "我对青霉素过敏")
    await hub.process_pending()
    return hub.repository.list_memories()[0]


def test_error_signatures_keep_codes_and_exception_names_only():
    assert error_signatures("又报 ECONNRESET 了，还有 ModuleNotFoundError 和 HTTP 502") == [
        "econnreset", "modulenotfounderror", "http 502"]
    assert error_signatures("出错了 Error: 没有细节") == []
    assert error_signatures("今天天气怎么样") == []


def test_mentioned_prefers_the_longer_name_and_whole_latin_words():
    assert mentioned("能不能吃阿莫西林胶囊", ["阿莫西林", "西林"]) == ["阿莫西林"]
    assert mentioned("rapid prototyping", ["api"]) == []
    assert mentioned("装依赖用 yarn 还是 npm", ["yarn", "npm", "包管理器"]) == ["yarn", "npm"]


def _filed(categories, members=()):
    from memhub.models import Memory
    return Memory(id="m", source_agent="a", content="x", categories=list(categories), category_members=list(members))


def test_a_member_the_memory_listed_vouches_for_it():
    rows = [{"memory": _filed(["青霉素类", "抗生素"], ["阿莫西林"]), "category": "青霉素类", "rank": 0, "hops": 1}]
    assert category_hits(rows, ["阿莫西林"], {"青霉素类": 1})[0].strong is True


def test_sharing_a_broad_category_only_strengthens():
    pdf_note = _filed(["开发工具"], ["chrome"])
    rows = [{"memory": pdf_note, "category": "开发工具", "rank": 0, "hops": 1}]
    hit = category_hits(rows, ["blender"], {"开发工具": 21})[0]
    assert hit.strong is False and hit.score > 0
    # Naming the broad category, or a member listed under it, does not vouch either; a narrow one does.
    assert category_hits([{**rows[0], "hops": 0}], ["chrome"], {"开发工具": 21})[0].strong is False
    assert category_hits([{**rows[0], "hops": 0}], ["开发工具"], {"开发工具": 21})[0].strong is False
    assert category_hits([{**rows[0], "hops": 0}], ["开发工具"], {"开发工具": 3})[0].strong is True


def test_scene_bar_rises_above_the_crowd_only_with_enough_scenes():
    assert scene_bar([0.9] * 10, 0.45, 0.08, 50, True) == 0.45
    assert scene_bar([0.6] * 60, 0.45, 0.08, 50, True) == pytest.approx(0.68)
    assert scene_bar([0.6] * 60, 0.45, 0.08, 50, False) == 0.45


@pytest.mark.asyncio
async def test_a_member_of_the_category_recalls_the_memory_without_shared_words(hub, two_agents):
    a, b = two_agents
    memory = await _allergy(hub, a)
    result = hub.hook_recall(b, "s2", "能不能吃阿莫西林")
    assert memory.id in result["memory_ids"]
    assert hub.hook_recall(b, "s3", "能不能吃头孢")["memory_ids"] == []


@pytest.mark.asyncio
async def test_the_routes_can_be_switched_off(hub, two_agents):
    a, b = two_agents
    await _allergy(hub, a)
    hub.runtime.set_config("settings", {"recall": {"understood_routes_enabled": False}})
    assert hub.hook_recall(b, "s2", "能不能吃阿莫西林")["memory_ids"] == []


@pytest.mark.asyncio
async def test_an_error_code_recalls_last_times_fix(hub, two_agents):
    a, b = two_agents
    fix = {"op": "add", "type": "experience", "scope": "user", "claim": "user_fact", "epistemic": "explicit",
           "content": "推送时遇到 ECONNRESET，改用 SSH 远程后解决",
           "evidence": [{"role": "user", "quote": "推送时遇到 ECONNRESET，改用 SSH 远程后解决"}]}
    use_fake_gateway(hub, [{"memories": [fix]}])
    turn(hub, a, "推送时遇到 ECONNRESET，改用 SSH 远程后解决")
    await hub.process_pending()
    memory = hub.repository.list_memories()[0]
    found = hub.recaller.search("又报 ECONNRESET 了", ["user/shared"], gate=hub._gate(hub.runtime.settings()["recall"]))
    assert memory.id in [h.memory.id for h in found]
    assert "signature" in next(h for h in found if h.memory.id == memory.id).signals


@pytest.mark.asyncio
async def test_the_scene_vector_recalls_a_question_about_the_situation(hub, two_agents):
    a, b = two_agents
    hub.runtime.set_config("model_providers", [{"id": "fake", "api_type": "openai", "base_url": "http://127.0.0.1:9/v1", "model": "chat"}])
    hub.runtime.set_config("model_purposes", {"embedding": {"provider_id": "fake", "model": "fake-embedding"}})

    def embed(text, timeout=None):
        key = hub.embedder.key(text)
        if (cached := hub.vectors.get(key)) is not None:
            return cached
        # The scene and a question about seeing a doctor point one way; the memory's own text another.
        vector = _normalize([1.0, 0.0, 0.0] if any(w in text for w in ("开药", "感冒")) else [0.0, 0.0, 1.0])
        hub.vectors.put(key, vector)
        return vector
    hub.embedder.embed = embed
    memory = await _allergy(hub, a)
    hub.embed_backfill()
    found = hub.recaller.search("我感冒了要吃什么", ["user/shared"], vector=hub._vector_for_text("我感冒了要吃什么"),
                                gate=hub._gate(hub.runtime.settings()["recall"]))
    hit = next(h for h in found if h.memory.id == memory.id)
    assert "scene" in hit.signals and "vector" not in hit.signals

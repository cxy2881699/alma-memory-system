"""Stage 2 of PRD v1.2: rank fusion across routes and in-turn de-duplication."""
from __future__ import annotations

from memhub.recall import Gate, _fuse, _same, rrf_merge


def test_rrf_prefers_a_memory_two_routes_rank_well_over_one_route_ranks_first():
    scores = {"lexical": {"a": 0.9, "b": 0.5, "c": 0.4}, "vector": {"b": 0.8, "d": 0.7}}
    fused = _fuse(scores, {"lexical": 1.0, "vector": 1.0}, 60)
    assert fused["b"] == 1.0 and fused["b"] > fused["a"] > fused["d"]


def test_rrf_ignores_score_scales():
    a = _fuse({"lexical": {"x": 0.3, "y": 0.2}}, {"lexical": 1.0}, 60)
    b = _fuse({"lexical": {"x": 30, "y": 20}}, {"lexical": 1.0}, 60)
    assert a == b


def test_zero_weight_route_does_not_rank():
    fused = _fuse({"lexical": {"x": 1}, "graph": {"y": 1}}, {"lexical": 1.0, "graph": 0.0}, 60)
    assert "y" not in fused


def test_near_duplicates_by_vector_or_by_words():
    gate = Gate(dedup_cosine=0.92)
    assert _same([1.0, 0.0], set(), [0.99, 0.141], set(), gate)
    assert not _same([1.0, 0.0], set(), [0.8, 0.6], set(), gate)
    assert _same(None, {"a", "b", "c", "d", "e", "f", "g"}, None, {"a", "b", "c", "d", "e", "f", "g", "h"}, gate)


def test_repeated_memory_is_injected_once(hub, two_agents):
    a, b = two_agents
    hub.remember(a, "本机 Trae 接入 Alma 记忆系统，注册独立 Agent trae@macbook 并写入全局 hooks", scope="user")
    hub.remember(a, "本机 Trae CN 接入 Alma 记忆系统，注册独立 Agent trae@macbook 并写入全局 hooks", scope="user")
    context = hub.hook_recall(b, "s", "Trae 接入 Alma 时写入的全局 hooks 在哪")["context"]
    assert context.count("trae@macbook") == 1


def test_fusion_and_dedup_can_be_turned_off(hub, two_agents):
    a, b = two_agents
    hub.remember(a, "本机 Trae 接入 Alma 记忆系统，注册独立 Agent trae@macbook 并写入全局 hooks", scope="user")
    hub.remember(a, "本机 Trae CN 接入 Alma 记忆系统，注册独立 Agent trae@macbook 并写入全局 hooks", scope="user")
    hub.runtime.set_config("settings", {"recall": {"dedup_enabled": False, "rrf_enabled": False}})
    assert hub.hook_recall(b, "s", "Trae 接入 Alma 时写入的全局 hooks 在哪")["context"].count("trae@macbook") == 2


def test_rewrites_add_to_the_prompt_but_never_outrank_its_first_hit():
    from memhub.recall import rewrite_weights
    from test_recall import _hit
    original = [_hit("P", 0.9), _hit("Q", 0.5)]
    rewrites = [[_hit("R", 0.8)], [_hit("R", 0.8)], [_hit("R", 0.8)]]
    merged = rrf_merge([original, *rewrites], limit=5, weights=rewrite_weights(3, 0.7))
    assert [h.memory.id for h in merged][0] == "P" and "R" in [h.memory.id for h in merged]

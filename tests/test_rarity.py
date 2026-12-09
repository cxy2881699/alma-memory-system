"""Stage 1 of PRD v1.2: rarity-weighted word scoring and the injection gate."""
from __future__ import annotations

from memhub.rarity import TermStats, query_keys
from memhub.text import terms

FILLER = "可以 其实 信息 并且 模型"


def _stats(texts: list[str]) -> TermStats:
    docs = [set(terms(t)) for t in texts]
    return TermStats.build(docs, set().union(*docs))


def test_common_words_are_dropped_and_rare_words_weigh_more():
    stats = _stats([f"{FILLER} 第{i}条" for i in range(60)] + ["面部 骨骼 绑定"])
    keys = query_keys(terms(f"{FILLER} 面部骨骼"), stats, 0.15, 50)
    assert "可以" not in keys.weights and "其实" not in keys.weights
    assert keys.coverage(set(terms("面部 骨骼 绑定"))) > 0.5
    assert keys.coverage(set(terms(FILLER))) == 0


def test_small_library_never_calls_a_word_common():
    stats = _stats(["UI 组件库使用 shadcn/ui"])
    keys = query_keys(terms("组件库用哪个"), stats, 0.15, 50)
    assert keys.coverage(set(terms("UI 组件库使用 shadcn/ui"))) > 0.2


def test_words_no_memory_contains_do_not_dilute_a_match():
    stats = _stats(["LLM 控制人脸 3D 模型", "部署流程"])
    long = "我其实想研究通过LLM来控制人脸3D模型精确变化，比如获取一个还算ok的模型" * 3
    assert query_keys(terms(long), stats, 0.15, 50).coverage(set(terms("LLM 控制人脸 3D 模型"))) > 0.5


def _library(hub, agent: str) -> None:
    for i in range(60):
        hub.remember(agent, f"第{i}号记录：{FILLER}都在这里出现", scope="user")
    hub.remember(agent, "用户要一份绑定好面部骨骼与肌肉的人脸资产", scope="user", memory_type="decision")


def test_unrelated_question_injects_nothing(hub, two_agents):
    a, b = two_agents
    _library(hub, a)
    result = hub.hook_recall(b, "s", f"{FILLER}，帮我看看部署脚本")
    assert result["context"] == "" and result["memory_ids"] == []
    import json

    rows = [json.loads(r["payload"]) for r in hub.runtime.db.execute("SELECT payload FROM events_log WHERE kind='recall.abstained'")]
    assert rows and {"query_keys", "best_coverage", "best_cosine", "after_dedup"} <= set(rows[0])
    assert rows[0]["best_coverage"] < 0.20 and rows[0]["after_dedup"] is False


def test_related_question_still_injects_the_right_memory(hub, two_agents):
    a, b = two_agents
    _library(hub, a)
    result = hub.hook_recall(b, "s", f"{FILLER}，面部骨骼绑定的资产找到了吗")
    assert "面部骨骼" in result["context"]
    assert "第1号记录" not in result["context"]


def test_gate_can_be_turned_off(hub, two_agents):
    a, b = two_agents
    _library(hub, a)
    hub.runtime.set_config("settings", {"recall": {"gate_enabled": False, "idf_enabled": False}})
    assert hub.hook_recall(b, "s", f"{FILLER}，帮我看看部署脚本")["context"] != ""


def test_explicit_recall_api_is_not_gated(hub, two_agents):
    a, b = two_agents
    _library(hub, a)
    assert hub.recall(b, "其实 信息")["items"]


def test_generic_words_and_an_unknown_name_do_not_make_a_match():
    texts = ["研究 Trae 的使用方式"] + [f"第{i}条 研究 使用" if i % 8 == 0 else f"第{i}条记录" for i in range(80)]
    keys = query_keys(terms("研究一下ccswitch怎么使用"), _stats(texts), 0.15, 50)
    assert keys.unmatched > 0
    assert not keys.matches(set(terms("研究 Trae 的使用方式")), 0.20)


def test_a_passing_entity_mention_does_not_vouch_for_unrelated_memories(hub, two_agents):
    from memhub.models import Entity

    a, b = two_agents
    for i in range(60):
        hub.remember(a, f"第{i}号记录：{FILLER}都在这里出现", scope="user")
    hub.remember(a, "厂房宣传片用 Blender 做预演", scope="user", memory_type="decision")
    hub.remember(a, "用 LLM 控制人脸 3D 模型的表情变化", scope="user", memory_type="decision")
    blender = Entity(id="ent_blender", name="Blender", type="tool", space="user/shared")
    hub.repository.put_entity(blender)
    for memory in hub.repository.list_memories():
        if "Blender" in memory.content:
            hub.index.upsert_memory(memory.model_copy(update={"entities": [blender.id]}))
    hub.index.upsert_entity(blender)
    result = hub.hook_recall(b, "s", "我想用 LLM 控制人脸 3D 模型精确变化，可以用 Blender")
    assert "人脸" in result["context"] and "厂房宣传片" not in result["context"]


def test_filler_cannot_stand_in_for_a_topic_the_library_lacks():
    texts = ["其实参数可以调大一点"] + [f"第{i}条记录 其他内容" for i in range(62)]
    keys = query_keys(terms("面部骨骼其实怎么绑定参数"), _stats(texts), 0.15, 50)
    assert not keys.matches(set(terms(texts[0])), 0.20)


def test_one_strong_word_is_enough_for_a_short_question():
    stats = _stats(["UI 组件库使用 shadcn/ui"] + [f"第{i}条记录" for i in range(60)])
    keys = query_keys(terms("组件库用哪个"), stats, 0.15, 50)
    assert keys.matches(set(terms("UI 组件库使用 shadcn/ui")), 0.20)


def test_s1_group_and_scheme_tokens_are_preserved():
    toks = set(terms("A、C两个组在B组的对比实验，最终选B和方案 B"))
    assert {"a组", "c组", "b组", "方案b"} <= toks
    stats = _stats(["实验B组混响参数更好，临时选B"] + [f"第{i}条日常记录" for i in range(60)])
    keys = query_keys(terms("实验B组当时是不是选B"), stats, 0.15, 50)
    assert "b组" in keys.rare
    assert "方案b" not in keys.rare  # local option labels reinforce context, never vouch alone


def test_s1_prior_smoothed_idf_and_meta_terms_do_not_vouch_alone():
    docs = [
        "最终版本修改了配置文件",
        "希望研究效果最好的方案",
        "采用 cordis 框架组织长期记忆",
        "音乐工程混音轨道参数",
    ] + [f"第{i}条独立记录" for i in range(60)]
    stats = _stats(docs)
    assert stats.idf("cordis") > stats.idf("希望")
    assert stats.idf("cordis") > stats.idf("最终")
    meta_keys = query_keys(terms("最终版本修改了哪个文件"), stats, 0.15, 50)
    assert not meta_keys.rare
    assert not meta_keys.matches(set(terms("最终版本修改了配置文件")), 0.20)
    protected = query_keys(terms("音乐效果最好的是哪个"), stats, 0.15, 50, protected_terms=frozenset({"音乐"}))
    assert "音乐" in protected.rare and "效果" not in protected.rare


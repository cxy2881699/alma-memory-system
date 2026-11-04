from __future__ import annotations

from memhub.text import relevance, strip_memory_context, terms


def test_mixed_chinese_english_terms():
    t = terms("项目支付方案使用 Polar 和 Next.js")
    assert {"支付", "方案", "polar", "next.js", "next"} <= set(t)
    assert "的支" not in terms("我们的支付方案")  # bigrams with function characters are dropped


def test_natural_chinese_questions_match():
    memory = set(terms("项目支付方案使用 Polar"))
    for question in ("我们的支付方案是什么", "支付用的哪家", "Polar 的 webhook 为什么报 401"):
        assert relevance(set(terms(question)), memory) >= 0.2, question
    assert relevance(set(terms("帮我写个排序函数")), memory) == 0


def test_injected_context_is_stripped():
    text = "<memory_context>\n- 旧记忆\n</memory_context>\n真正的问题"
    assert strip_memory_context(text) == "真正的问题"


def test_hook_recall_formats_dedups_and_respects_threshold(hub, two_agents):
    a, b = two_agents
    hub.remember(a, "支付方案使用 Polar，因为它支持中国卖家", scope="user", memory_type="decision")
    first = hub.hook_recall(b, "session-1", "支付那块现在用的哪家？")
    assert first["context"].startswith("<memory_context>")
    assert "[决定] 支付方案使用 Polar" in first["context"]
    assert "来源：claude-code@macmini" in first["context"]
    again = hub.hook_recall(b, "session-1", "支付那块再确认一下")
    assert again["context"] == ""  # already delivered in this session
    other_session = hub.hook_recall(b, "session-2", "支付用的哪家")
    assert other_session["context"]
    assert hub.hook_recall(b, "session-3", "今天天气怎么样")["context"] == ""


def test_deep_recall_brings_back_the_original_turn(hub, two_agents):
    a, b = two_agents
    hub.remember(a, "登录接口返回 401 是因为 token 过期时间配置成了秒", scope="user", memory_type="experience")
    deep = hub.hook_recall(b, "s", "当时登录 401 的原文是怎么说的？")
    assert deep["deep"] is True
    assert "原始对话" in deep["context"] and "用户：" in deep["context"]


def test_unprocessed_turns_are_offered_as_raw_lines(hub, two_agents):
    from memhub.models import SourceEvent, utcnow

    a, b = two_agents
    hub.cognition.ingest_many([SourceEvent(event_id="evt_raw_1", agent_id=a, session_id="old", occurred_at=utcnow(),
                                           user_text="Stripe 的 webhook 密钥放在 1Password 里")], author=a)
    result = hub.hook_recall(b, "new", "Stripe webhook 密钥在哪")
    assert "[尚未整理]" in result["context"]

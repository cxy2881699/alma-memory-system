"""Episodes (processes), entity relations, timelines and multi-level consolidation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from memhub.cognitive import Changes
from memhub.models import SourceEvent, utcnow
from memhub.recall import is_recap
from memhub.text import time_range


def say(hub, agent, n, text, memories=(), episode=None, relations=(), session="s", when=None):
    event = SourceEvent(event_id=f"evt_st{n}", agent_id=agent, session_id=session, turn_index=n,
                        occurred_at=when or utcnow(), user_text=text)
    hub.cognition.ingest_many([event], author=agent)
    proposals = [{"op": "add", "type": "fact", "scope": "user", "content": c, "epistemic": "explicit",
                  "evidence": [{"role": "user", "quote": q}], "entities": [{"name": e, "type": "tool"} for e in ents]}
                 for c, q, ents in memories]
    extra = {"episode": episode or {"op": "none"},
             "relations": [{"subject": s, "predicate": p, "object": o, "replaces_previous": r, "quote": q} for s, p, o, r, q in relations]}
    return hub.cognition.apply_extraction(hub.repository.get_event(event.event_id), proposals, {}, "fake", extra=extra)


def test_an_episode_collects_ordered_steps_across_turns(hub, two_agents):
    a, b = two_agents
    say(hub, a, 1, "webhook 一直签名失败，帮我查查", episode={"op": "new", "title": "排查 webhook", "goal": "签名通过",
        "step": {"kind": "goal", "text": "签名一直失败", "quote": "一直签名失败"}})
    episode = hub.repository.list_episodes()[0]
    say(hub, b, 2, "webhook 换成原始请求体就通过了", [("签名要用原始请求体", "换成原始请求体", ["webhook"])],
        {"op": "continue", "target_id": episode.id, "status": "succeeded", "outcome": "改用原始请求体",
         "step": {"kind": "result", "text": "改用原始请求体后通过", "quote": "就通过了"}})
    episode = hub.repository.get_episode(episode.id)
    assert [s.kind for s in episode.steps] == ["goal", "result"] and episode.status == "succeeded"
    assert [s.agent_id for s in episode.steps] == [a, b]  # one process, two agents
    assert episode.memory_ids and episode.entities
    # A step without a verbatim quote is not recorded.
    say(hub, a, 3, "顺便看看日志", episode={"op": "continue", "target_id": episode.id, "step": {"text": "看日志", "quote": "不存在的原文"}})
    assert len(hub.repository.get_episode(episode.id).steps) == 2
    context = hub.hook_recall(a, "new-session", "webhook 签名之前怎么解决的")["context"]
    assert "[经历·已解决] 排查 webhook" in context and "2.改用原始请求体后通过" in context


def test_relations_end_instead_of_being_deleted(hub, two_agents):
    a, _ = two_agents
    say(hub, a, 1, "首页由张伟负责", [("张伟负责首页", "首页由张伟负责", ["张伟", "首页"])],
        relations=[("张伟", "负责", "首页", False, "首页由张伟负责")])
    say(hub, a, 2, "首页改由李娜负责", [("李娜负责首页", "首页改由李娜负责", ["李娜", "首页"])],
        relations=[("李娜", "负责", "首页", True, "首页改由李娜负责")])
    relations = {hub.repository.get_entity(r.subject).name: r for r in hub.repository.list_relations()}
    assert relations["张伟"].status == "ended" and relations["张伟"].valid_to
    assert relations["李娜"].status == "active"
    context = hub.hook_recall(a, "s2", "首页现在谁负责")["context"]
    assert "李娜 负责 首页" in context and "张伟 负责" not in context
    # Relations only between entities that exist.
    say(hub, a, 3, "首页依赖某个不存在的东西", relations=[("首页", "依赖", "不存在的东西", False, "首页依赖")])
    assert len(hub.repository.list_relations()) == 2


def test_time_questions_recall_that_period_only_when_asking_about_it(hub, two_agents):
    a, b = two_agents
    last_week = utcnow() - timedelta(days=7)
    say(hub, a, 1, "数据库定了用 PostgreSQL", [("数据库用 PostgreSQL", "数据库定了用 PostgreSQL", [])], when=last_week)
    start, end = time_range("上周做了什么")
    assert start < last_week.isoformat() < end or start <= last_week.isoformat()
    assert is_recap("上周做了什么") and not is_recap("今天天气怎么样")
    assert "PostgreSQL" in hub.hook_recall(b, "s1", "上周做了什么")["context"]
    assert hub.hook_recall(b, "s2", "今天天气怎么样")["context"] == ""
    assert time_range("最近3天", datetime(2026, 11, 4, 12, tzinfo=timezone.utc)) is not None


def test_insights_build_on_insights_and_on_finished_episodes(hub, two_agents):
    a, _ = two_agents
    say(hub, a, 1, "发布前先跑测试", [("发布前跑测试", "发布前先跑测试", [])],
        episode={"op": "new", "title": "发布 v1", "step": {"kind": "result", "text": "发布成功", "quote": "发布前先跑测试"},
                 "status": "succeeded", "outcome": "测试先行"})
    say(hub, a, 2, "上线后要看监控", [("上线后看监控", "上线后要看监控", [])])
    memories = {m.content: m for m in hub.repository.list_memories()}
    episodes = {e.id: e for e in hub.repository.list_episodes()}
    episode_id = next(iter(episodes))
    actor = "memory-hub@macmini"
    changes = Changes(hub.repository)
    hub.cognition._apply_consolidation(changes, {"insights": [
        {"content": "发布要测试先行", "derived_from": [episode_id]},  # one finished process is enough
        {"content": "上线前后都要验证", "derived_from": [m.id for m in memories.values()]},
    ]}, {m.id: m for m in memories.values()}, "user/shared", actor, episodes)
    hub.cognition._commit(changes, kind="consolidate", actor=actor)
    level_one = [m for m in hub.repository.list_memories() if m.layer == "core"]
    assert sorted(m.level for m in level_one) == [1, 1]
    changes = Changes(hub.repository)
    hub.cognition._apply_consolidation(changes, {"insights": [{"content": "交付质量靠全程验证", "derived_from": [m.id for m in level_one]}]},
                                       {m.id: m for m in level_one}, "user/shared", actor)
    hub.cognition._commit(changes, kind="consolidate", actor=actor)
    top = next(m for m in hub.repository.list_memories() if m.content == "交付质量靠全程验证")
    assert top.level == 2
    graph = hub.memory_graph()
    kinds = {n["kind"] for n in graph["nodes"]}
    assert {"episode", "core", "memory", "event", "agent"} <= kinds
    assert {"includes", "learned", "derived_from", "extracted", "captured"} <= {l["type"] for l in graph["links"]}


def test_deprecating_a_turn_trims_episodes_and_relations(hub, two_agents):
    a, _ = two_agents
    say(hub, a, 1, "开始迁移数据库：PostgreSQL 搬到 Supabase", episode={"op": "new", "title": "迁移数据库", "step": {"kind": "goal", "text": "开始迁移", "quote": "开始迁移数据库"}},
        memories=[("迁移到 Supabase", "开始迁移数据库", ["Supabase", "PostgreSQL"])],
        relations=[("PostgreSQL", "部署在", "Supabase", False, "开始迁移数据库")])
    hub.deprecate_event("evt_st1")
    assert hub.repository.list_episodes()[0].status == "deprecated"
    assert hub.repository.list_relations()[0].status == "deprecated"
    assert "迁移" not in hub.hook_recall(a, "s9", "迁移数据库的过程")["context"]

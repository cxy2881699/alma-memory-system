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


# ---------------------------------------------------------------------- ranking and packing
import math
from datetime import datetime, timedelta, timezone

from memhub.models import Evidence, Memory
from memhub.recall import HEADER, Hit, Recaller, fit, fit_blocks, rrf_merge
from memhub.text import is_historical


def _memory(mid: str, content: str = "x", memory_type: str = "fact", age_days: float = 0) -> Memory:
    at = datetime.now(timezone.utc) - timedelta(days=age_days)
    return Memory(id=mid, type=memory_type, content=content, space="user/shared", source_agent="a",
                  evidence=[Evidence(event_id="e", revision=1, role="user", quote=content)],
                  created_at=at, updated_at=at)


def _hit(mid: str, score: float, reasons: list[str] | None = None) -> Hit:
    return Hit(_memory(mid), score, score, reasons or ["lexical"])


def test_rrf_merge_prefers_multi_route():
    original = [_hit("B", 0.9), _hit("A", 0.5)]
    rewritten = [_hit("C", 0.8), _hit("A", 0.7, ["vector"])]
    merged = rrf_merge([original, rewritten], limit=5)
    ids = [h.memory.id for h in merged]
    assert ids.index("A") < ids.index("B")
    a = merged[ids.index("A")]
    assert a.score == 0.7 and "rewrite" in a.reasons and {"lexical", "vector"} <= set(a.reasons)
    assert "rewrite" not in merged[ids.index("B")].reasons
    assert original[1].reasons == ["lexical"]  # inputs are not mutated


def test_rrf_merge_keeps_original_first_on_ties():
    merged = rrf_merge([[_hit("O", 0.4)], [_hit("R", 0.4)]], limit=5)
    assert [h.memory.id for h in merged][0] == "O"


def test_fit_blocks_no_orphan_evidence():
    assert len(HEADER) + 40 == 84
    main, evidence, other = "m" * 249, "e" * 99, "o" * 39  # each line costs len + 1
    blocks = [[main, evidence], [other]]
    assert fit_blocks(blocks, 300) == [other]
    assert fit([main, evidence, other], 300) == [evidence, other]  # the old flat packing orphans evidence


def test_fit_blocks_keeps_main_line_when_evidence_does_not_fit():
    assert fit_blocks([["m" * 100, "e" * 200]], 300) == ["m" * 100]


class _StubIndex:
    """Just enough of LocalIndex for Recaller.search: a fixed lexical candidate list."""

    graph = None

    def __init__(self, memories: list[Memory]):
        self.memories = memories

    def memory_candidates(self, query_terms, spaces, statuses):
        return [{"memory": m, "terms": set(query_terms)} for m in self.memories]

    def entities_in(self, spaces):
        return []

    def memories_about(self, linked, spaces, statuses):
        return []

    def memories_in_range(self, start, end, spaces, statuses):
        return []


def _score(memory: Memory, query: str = "部署 流程") -> float:
    return Recaller(_StubIndex([memory])).search(query, ["user/shared"])[0].score


def test_recency_by_type():
    # score = rel * (0.75 + 0.15 * recency + 0.10 * confidence), rel = 1 for the stub
    def recency(memory: Memory) -> float:
        return (_score(memory) - 0.75 - 0.10 * memory.confidence) / 0.15

    assert abs(recency(_memory("p", memory_type="preference", age_days=60)) - math.exp(-60 / 730)) < 0.01
    assert abs(recency(_memory("t", memory_type="todo", age_days=21)) - math.exp(-1)) < 0.01
    assert abs(recency(_memory("u", memory_type="unknown", age_days=90)) - math.exp(-1)) < 0.01


def test_historical_neutral_recency():
    fresh = _memory("fresh", memory_type="experience", age_days=3)
    old = _memory("old", memory_type="experience", age_days=30)
    recaller = Recaller(_StubIndex([old, fresh]))
    normal = recaller.search("部署 流程", ["user/shared"])
    assert normal[0].memory.id == "fresh" and normal[0].score > normal[1].score
    historical = recaller.search("上次 部署 流程", ["user/shared"])
    assert historical[0].score == historical[1].score


def test_historical_detection():
    for q in ("上次那个报错是什么", "how did we fix it last time", "之前怎么配的"):
        assert is_historical(q), q
    for q in ("however this works", "every request", "fix it before merge", "最近改的代码"):
        assert not is_historical(q), q


# ---------------------------------------------------------------------- session context (no model)
def _session_with_stripe_turn(hub, agent: str, other: str) -> None:
    hub.remember(other, "Stripe webhook 返回 400 是因为签名密钥配错了", scope="user", memory_type="experience")
    hub.capture_turns(agent, "s", [{"user": "帮我看下 webhook 回调为什么失败",
                                    "assistant_text": "Stripe webhook 返回 400，签名校验没通过"}])


def test_look_back_uses_recent_turns_of_the_session(hub, two_agents):
    a, b = two_agents
    _session_with_stripe_turn(hub, b, a)
    result = hub.hook_recall(b, "s", "上次那个报错是什么")
    assert "Stripe" in result["context"]
    strategy = hub.runtime.db.execute("SELECT strategy_version FROM deliveries ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert strategy == "recall-v2-context"


def test_session_context_can_be_turned_off(hub, two_agents):
    a, b = two_agents
    _session_with_stripe_turn(hub, b, a)
    hub.runtime.set_config("settings", {"recall": {"context_turns": 0}})
    assert "Stripe" not in hub.hook_recall(b, "s", "上次那个报错是什么")["context"]


def test_prompts_without_references_ignore_session_context(hub, two_agents):
    a, b = two_agents
    _session_with_stripe_turn(hub, b, a)
    assert "Stripe" not in hub.hook_recall(b, "s", "帮我写个排序函数")["context"]


def test_words_not_overlapping_pairs():
    assert {"阿莫西林", "吃"} <= set(terms("我能吃阿莫西林吗"))
    assert "户对" not in terms("用户对青霉素类药物过敏")  # pairs across word boundaries are gone
    assert "库" in terms("组件库用哪个")  # an unknown guess keeps its dictionary pieces


def test_learned_names_come_out_whole_and_old_text_still_matches():
    from memhub.text import add_words
    before = set(terms("千帆记忆的隐式推理"))
    add_words(["千帆记忆"])
    after = set(terms("千帆记忆的隐式推理"))
    assert "千帆记忆" in after and before <= after


def test_different_versions_are_not_duplicates():
    from memhub.recall import Gate, Recaller
    a, b = _hit("A", 0.9), _hit("B", 0.8)
    a.memory.content, b.memory.content = "PRD v1.2 已定稿，按阶段上线", "PRD v1.3 已定稿，按阶段上线"
    picked = Recaller(None).select_distinct([a, b], 5, Gate(dedup_cosine=0.92))
    assert [h.memory.id for h in picked] == ["A", "B"]
    same = _hit("C", 0.7)
    same.memory.content = "PRD v1.2 已定稿，按阶段上线"
    assert [h.memory.id for h in Recaller(None).select_distinct([a, same], 5, Gate(dedup_cosine=0.92))] == ["A"]


def test_a_memory_restated_with_an_update_is_a_duplicate():
    """Same task extracted twice, once with "已写成 PRD" appended: one is enough, even with no vectors."""
    from memhub.recall import Gate, Recaller
    a, b = _hit("A", 0.9), _hit("B", 0.8)
    a.memory.content = "用户要设计一套机制，检测号池供应商是否在请求中注入了提示词前缀，并在返回内容里删掉痕迹，冒充零注入接口。"
    b.memory.content = a.memory.content + "设计已写成 workspace 仓库下的 prd-detection.md。"
    assert [h.memory.id for h in Recaller(None).select_distinct([a, b], 5, Gate())] == ["A"]
    short = _hit("C", 0.7)
    short.memory.content = "检测号池"
    assert [h.memory.id for h in Recaller(None).select_distinct([a, short], 5, Gate())] == ["A", "C"]


def test_everyday_words_do_not_make_a_topic():
    from memhub.rarity import TermStats, query_keys
    from memhub.text import terms
    docs = [set(terms("继续安装 ECC，跳过 Cursor 测试"))] + [set(terms(f"第{i}条：图文手册的截图")) for i in range(60)]
    keys = query_keys(terms("继续"), TermStats.build(docs, set().union(*docs)), 0.15, 50)
    assert not keys.rare
    assert not keys.matches(docs[0], 0.20)


def test_s2_agent_action_penalty_and_inference_formatting(hub, two_agents):
    from memhub.cognitive import Changes
    from memhub.models import Claim
    from memhub.recall import draft_line, memory_line

    a, b = two_agents
    hub.remember(a, "Redis 缓存过期时间统一设为 300 秒", scope="user", memory_type="fact")
    hub.remember(a, "Agent 将 Redis 缓存过期时间设为 300 秒", scope="user", memory_type="fact")
    memories = {m.content: m for m in hub.repository.list_memories()}
    user_mem = memories["Redis 缓存过期时间统一设为 300 秒"].model_copy(
        update={"inference": "避免高频接口击穿下游数据库"}
    )
    agent_mem = memories["Agent 将 Redis 缓存过期时间设为 300 秒"].model_copy(
        update={"claim": Claim.agent_action}
    )
    changes = Changes(hub.repository)
    changes.put(user_mem, "update")
    changes.put(agent_mem, "update")
    hub.cognition._commit(changes, kind="explicit", actor=a)

    hits = hub.recaller.search("Redis 缓存过期时间", ["user/shared"])
    assert [h.memory.id for h in hits[:2]] == [user_mem.id, agent_mem.id]
    assert hits[0].score > hits[1].score and "agent_action" in hits[1].reasons

    line = memory_line(user_mem)
    assert "推论：避免高频接口击穿下游数据库" in line and line.endswith(f"#{user_mem.id}")
    dline = draft_line(user_mem, "drf_demo")
    assert "推论：避免高频接口击穿下游数据库" in dline and dline.endswith("#drf_demo")


def test_s3_semantic_veto_blocks_marginal_lexical_homonym_noise(hub, two_agents):
    from memhub.recall import Gate, VectorQuery

    a, _ = two_agents
    for i in range(60):
        hub.remember(a, f"第{i}号归档记录：独立项目备忘录", scope="user")
    m_music_id = hub.remember(a, "FluidSynth 钢琴混音鼓组声场渲染参数配置", scope="user", memory_type="experience")["memory_ids"][0]
    m_3d_id = hub.remember(a, "Blender 角色贴图毛发渲染参数", scope="user", memory_type="experience")["memory_ids"][0]
    m_high_cov_id = hub.remember(a, "钢琴混音鼓组声场渲染参数归档", scope="user", memory_type="experience")["memory_ids"][0]
    m_offline = hub.repository.get_memory(
        hub.remember(a, "音频母带离线渲染参数", scope="user", memory_type="experience")["memory_ids"][0]
    )
    vecs = {
        m_music_id: [0.96, 0.28],
        m_3d_id: [0.20, 0.98],       # marginal lexical overlap (<0.35) + cosine 0.20 < 0.35 -> vetoed
        m_high_cov_id: [0.20, 0.98], # high lexical overlap (>=0.35) -> never vetoed even if vector disagrees
    }
    vq = VectorQuery(vector=[1.0, 0.0], lookup=lambda m: vecs.get(m.id))
    gate = Gate(rarity=True, enabled=True, veto_cosine=0.35, unconfirmed_coverage=0.35)
    query = "FluidSynth 钢琴混音鼓组声场渲染参数怎么调"
    hits = hub.recaller.search(query, ["user/shared"], vector=vq, gate=gate)
    hit_ids = [h.memory.id for h in hits]
    assert m_music_id in hit_ids
    assert m_high_cov_id in hit_ids
    assert m_3d_id not in hit_ids
    # Memories without cached vectors are never falsely vetoed when embeddings are missing.
    if hub.recaller.query_keys(query, gate, ["user/shared"]).matches(set(terms(m_offline.content)), gate.min_coverage):
        assert m_offline.id in hit_ids


def test_s4_episode_windowing_and_workspace_subpath_focus(hub, two_agents):
    from memhub.models import Episode, EpisodeStep, utcnow

    a, b = two_agents
    now = utcnow()
    bloated_steps = [
        EpisodeStep(order=1, text="初始化工程目录", event_id="e1", quote="初始化", at=now),
        EpisodeStep(order=2, text="顺手检查了 ClickHouse 分区表配置", event_id="e2", quote="检查", at=now),
    ] + [
        EpisodeStep(order=i, text=f"调整前端按钮圆角与阴影样式第{i}版", event_id=f"e{i}", quote="样式", at=now)
        for i in range(3, 28)
    ]
    bloated = Episode(
        id="ep_bloated", space="user/shared", title="前端样式走查", status="ongoing",
        goal="统一按钮视觉细节", steps=bloated_steps, source_agent=a, started_at=now, updated_at=now,
    )
    focused = Episode(
        id="ep_focused", space="user/shared", title="ClickHouse 分区表性能排查", status="succeeded",
        goal="定位 ClickHouse 分区表慢查询", outcome="合并零碎分区后恢复正常",
        steps=[EpisodeStep(order=1, text="定位到 ClickHouse 分区表过多", event_id="ef1", quote="ClickHouse", at=now)],
        source_agent=a, started_at=now, updated_at=now,
    )
    for ep in (bloated, focused):
        hub.repository.put_episode(ep)
        hub.index.upsert_episode(ep)

    eps = hub.recaller.episodes("ClickHouse 分区表怎么排查", ["user/shared"])
    assert [e.id for e in eps] == ["ep_focused"]

    ws = hub.os_home / "workspace"
    sub_music = ws / "music-pilot"
    sub_avatar = ws / "avatar-rig"
    sub_music.mkdir(parents=True)
    sub_avatar.mkdir(parents=True)
    # Register root workspace first so subfolders resolve into the shared workspace project.
    hub.remember(a, "workspace 根目录初始化说明", cwd=str(ws))
    m1_id = hub.remember(a, "导出采样率固定为 48kHz（music-pilot 混音规范）", cwd=str(sub_music), memory_type="convention")["memory_ids"][0]
    m2_id = hub.remember(a, "导出采样率固定为 16kHz（avatar-rig 语音驱动规范）", cwd=str(sub_avatar), memory_type="convention")["memory_ids"][0]

    r_music = hub.hook_recall(b, "s-music", "导出采样率固定为多少", cwd=str(sub_music))
    r_avatar = hub.hook_recall(b, "s-avatar", "导出采样率固定为多少", cwd=str(sub_avatar))
    assert r_music["memory_ids"][0] == m1_id
    assert r_avatar["memory_ids"][0] == m2_id


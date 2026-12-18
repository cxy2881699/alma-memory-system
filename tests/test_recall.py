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


def test_s5_zero_cost_session_context_anchors_option_pick_and_blocks_unrelated_prompt(hub, two_agents):
    a, b = two_agents
    hub.remember(a, "三首风格化音乐（City Pop、交响、中国风）评估数字音频工作站重做方案", scope="user", memory_type="decision")
    hub.capture_turns(b, "s-opt", [{
        "user": "三首风格化音乐（City Pop、交响、中国风）怎么重做？方案A继续代码合成，方案B换数字音频工作站",
        "assistant_text": "方案B可以利用免费数字音频工作站改善混音融合度",
    }])
    picked = hub.hook_recall(b, "s-opt", "选B，免费开源的这类工具很多")
    assert "City Pop" in picked["context"]
    strategy = hub.runtime.db.execute("SELECT strategy_version FROM deliveries ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert strategy == "recall-v2-context"

    # A standalone unrelated coding command in another session with the same history must NOT drag in City Pop.
    hub.capture_turns(b, "s-other", [{
        "user": "三首风格化音乐（City Pop、交响、中国风）怎么重做？",
        "assistant_text": "可以换数字音频工作站",
    }])
    unrelated = hub.hook_recall(b, "s-other", "帮我写个归并排序函数")
    assert "City Pop" not in unrelated["context"]


def test_s5_turn_window_dedup_clarification_bypass_and_emission_compensation(hub, two_agents):
    a, b = two_agents
    hub.runtime.set_config("settings", {"recall": {"dedup_turns": 4}})
    polar_id = hub.remember(a, "支付渠道统一使用 Polar 收款", scope="user", memory_type="decision")["memory_ids"][0]

    t1 = hub.hook_recall(b, "s-dedup", "支付渠道用的哪家")
    assert polar_id in t1["memory_ids"]
    # Turn 2: ordinary repeat within dedup_turns -> suppressed
    t2 = hub.hook_recall(b, "s-dedup", "支付渠道再确认一下")
    assert t2["context"] == ""
    # Turn 3: explicit user clarification ("不是说…") -> bypasses dedup to keep context grounded
    t3 = hub.hook_recall(b, "s-dedup", "不是说不能用 Polar，我的意思是确认它的结算周期")
    assert polar_id in t3["memory_ids"]
    # Advance 4 unrelated turns so turn_seq - last_delivered_turn >= 4 -> unlocked again
    for i in range(4):
        hub.hook_recall(b, "s-dedup", f"顺便看下第{i}个静态常量命名")
    t_after_window = hub.hook_recall(b, "s-dedup", "支付渠道用的哪家")
    assert polar_id in t_after_window["memory_ids"]

    # Revise the already-delivered memory -> next turn emits an explicit [更正] compensation notice once
    rev = hub.correct(polar_id, "支付渠道改为 Stripe 收款")
    comp_turn = hub.hook_recall(b, "s-dedup", "帮我看下目录结构")
    assert f"[更正] 本会话此前提供的记忆 #{polar_id} 已更新为：支付渠道改为 Stripe 收款" in comp_turn["context"]
    assert rev.memory_id in comp_turn["memory_ids"]
    # Subsequent turn does not repeat the compensation notice
    next_turn = hub.hook_recall(b, "s-dedup", "再看下日志格式")
    assert "[更正]" not in next_turn["context"]

    # Deprecate the delivered memory -> next turn emits deprecation compensation once
    hub.deprecate(polar_id, reason="业务线停用")
    dep_turn = hub.hook_recall(b, "s-dedup", "继续整理配置")
    assert f"[更正] 本会话此前提供的记忆 #{polar_id} 已被弃用" in dep_turn["context"]
    assert "[更正]" not in hub.hook_recall(b, "s-dedup", "继续下一步")["context"]


def test_s5_disconnect_rolls_back_delivery_and_pending_context(hub, two_agents):
    a, b = two_agents
    polar_id = hub.remember(a, "支付渠道统一使用 Polar 收款", scope="user", memory_type="decision")["memory_ids"][0]

    uncommitted = hub.hook_recall(b, "s-disc", "支付渠道用的哪家", commit_delivery=False)
    assert polar_id in uncommitted["memory_ids"] and "_delivery" in uncommitted
    hub.rollback_delivery(uncommitted["_delivery"])
    assert not hub.runtime.delivered_recently(f"{b}|s-disc", 3600)
    kinds = [r["kind"] for r in hub.runtime.db.execute("SELECT kind FROM events_log")]
    assert "recall.client_disconnected" in kinds
    # Next turn still delivers Polar because the disconnected turn was rolled back
    retried = hub.hook_recall(b, "s-disc", "支付渠道用的哪家")
    assert polar_id in retried["memory_ids"]

    # Cursor prepare + hook_mid disconnect rollback restores pending_context
    prep = hub.hook_recall(b, "s-cursor", "支付渠道用的哪家", mode="prepare")
    assert prep["prepared"] is True
    mid_uncommitted = hub.hook_mid(b, "s-cursor", commit_delivery=False)
    assert polar_id in mid_uncommitted["memory_ids"]
    hub.rollback_delivery(mid_uncommitted["_delivery"])
    mid_retried = hub.hook_mid(b, "s-cursor")
    assert polar_id in mid_retried["memory_ids"]


def test_s5_draft_vector_backfill_and_paraphrase_recall(hub, two_agents):
    from test_vectors import enable_fake_vectors

    a, b = two_agents
    hub.runtime.set_config("settings", {"drafts": {"enabled": True}})
    enable_fake_vectors(hub)
    hub.remember(a, "支付方案使用 Polar", scope="user")
    assert hub.repository.list_memories() == []
    assert hub.embed_backfill() == 1
    assert hub.embed_backfill() == 0
    recalled = hub.hook_recall(b, "s-draft-vec", "收款平台选的谁")
    assert "[阶段性·事实] 支付方案使用 Polar" in recalled["context"]


def test_s6_task_notification_stripped_and_long_paste_does_not_misfire_deep(hub, two_agents, tmp_path):
    from memhub import hook as hook_mod
    from memhub.recall import is_deep

    a, b = two_agents
    hub.remember(a, "安装 ECC 插件任务已完成", scope="user")
    notif = "<task-notification><task-id>bu5qo813r</task-id><status>completed</status><summary>done</summary></task-notification>"
    res = hub.hook_recall(b, "s-notif", notif)
    assert res == {"context": "", "memory_ids": []}
    assert hub.runtime.get_session_prompt_history(b, "s-notif", 5) == []

    # Hook CLI client also drops pure notification payloads without any HTTP call
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "claude.json").write_text(
        '{"agent_id":"claude@local","kind":"claude","token":"t","hub_url":"http://127.0.0.1:9"}',
        encoding="utf-8",
    )
    assert hook_mod.run("recall", "claude", tmp_path, f'{{"session_id":"s1","prompt":"{notif}"}}') is None

    settings = hub.runtime.settings()
    assert is_deep("当时登录 401 的原话是怎么说的？", settings) is True
    assert is_deep("```markdown\n当时原话记录\n```\n帮我格式化上面这段代码块", settings) is False
    long_report = ("这是一份关于系统架构与性能指标的详细分析报告。" * 20) + "当时系统返回了空列表。" + ("后续还需要继续观察监控曲线与延迟分布。" * 20)
    assert len(long_report) > 600
    assert is_deep(long_report, settings) is False
    assert is_deep(long_report + "\n请帮我查一下这段问题的原始记录和原话", settings) is True


def test_s6_neo4j_dynamic_bar_hybrid_rrf_latest_and_polarity_dedup(hub, two_agents):
    from memhub.defaults import DEFAULTS
    from memhub.recall import Gate, Recaller, VectorQuery

    a, _ = two_agents
    # 1. Neo4j graph=True applies the exact same p90 + margin bar as SQLite
    mems = [_memory(f"m_{i}", f"音乐合成测试记录第{i}条") for i in range(60)]
    target = _memory("m_target", "独立乐器混响空间定位")
    marginal = _memory("m_marginal", "边缘噪声泛化向量记录")

    class _GraphStubIndex(_StubIndex):
        graph = True

        def term_fingerprint(self_inner):
            return (len(self_inner.memories),)

        def term_documents(self_inner, statuses, known):
            return [set(terms(m.content)) for m in self_inner.memories], {}

        def entity_counts(self_inner, statuses):
            return len(self_inner.memories), {}

        def count_recallable_memories(self_inner, spaces, statuses):
            return len(self_inner.memories)

        def recallable_memories_with_scenes(self_inner, spaces, statuses):
            return []

        def vector_search(self_inner, vec, spaces, statuses, limit):
            scored = [(target, 0.56), (marginal, 0.47), *[(m, 0.43) for m in mems]]
            return scored[:limit]

        def memory_candidates(self_inner, query_terms, spaces, statuses):
            return []

        def categories_in(self_inner, spaces, statuses):
            return {}

        def taxonomy_names(self_inner, spaces):
            return set()

        def recallable_memories(self_inner, spaces, statuses):
            return list(self_inner.memories)

    gate = Gate.from_settings(DEFAULTS["recall"])
    vq = VectorQuery(vector=[1.0, 0.0], lookup=lambda m: None)
    graph_hits = Recaller(_GraphStubIndex([*mems, target, marginal])).search(
        "空间混响怎么摆位", ["user/shared"], vector=vq, gate=gate
    )
    # p90 is 0.43 -> bar = max(0.45, 0.43 + 0.08 = 0.51), so marginal (0.47) is blocked and target (0.56) passes!
    assert [h.memory.id for h in graph_hits] == ["m_target"]

    # 2. Hybrid RRF (0.6*RRF + 0.4*rel) prevents a marginal core memory from overtaking a high-coverage match
    for i in range(55):
        hub.remember(a, f"背景归档条目编号 {i}：日常工程巡检记录", scope="user")
    strong_id = hub.remember(a, "FluidSynth 钢琴混音器声场母带采样率固定为 48kHz", scope="user", memory_type="decision")["memory_ids"][0]
    weak_core_id = hub.remember(a, "通用音频采样率基础知识整理", scope="user", memory_type="insight")["memory_ids"][0]
    weak_core = hub.repository.get_memory(weak_core_id).model_copy(update={"layer": "core"})
    hub.repository.put_memory(weak_core)
    hub.index.upsert_memory(weak_core)
    ranked = hub.recaller.search("FluidSynth 钢琴混音器声场母带采样率是多少", ["user/shared"], gate=gate)
    assert ranked[0].memory.id == strong_id

    # 3. `is_latest` steep freshness favours 1-day-old decision over 35-day-old decision
    old_dec = _memory("dec_old", "导出混音母带响度标准为 -16 LUFS", memory_type="decision", age_days=35)
    new_dec = _memory("dec_new", "导出混音母带响度标准为 -14 LUFS", memory_type="decision", age_days=0.5)
    for m in (old_dec, new_dec):
        hub.repository.put_memory(m)
        hub.index.upsert_memory(m)
    latest_hits = hub.recaller.search("最新的导出混音母带响度标准是多少", ["user/shared"], gate=Gate())
    by_id = {h.memory.id: h for h in latest_hits}
    assert by_id["dec_new"].score > by_id["dec_old"].score * 1.25
    assert "latest" in by_id["dec_new"].reasons

    # 4. Polarity reversal dedup: newer cancellation suppresses older affirmative twin in the same turn
    cancel_hit = _hit("m_cancel", 0.92)
    cancel_hit.memory.content = "取消 Seedream 自动配图生成流程"
    affirm_hit = _hit("m_affirm", 0.85)
    affirm_hit.memory.content = "采用 Seedream 自动配图生成流程"
    p_vecs = {"m_cancel": [0.95, 0.31], "m_affirm": [0.95, 0.31]}
    deduped = Recaller(None).select_distinct(
        [cancel_hit, affirm_hit], 5, Gate(dedup_cosine=0.92),
        VectorQuery(vector=[1.0, 0.0], lookup=lambda m: p_vecs.get(m.id)),
    )
    assert [h.memory.id for h in deduped] == ["m_cancel"]
    assert "covers:m_affirm" in deduped[0].reasons


def test_s6_recall_gated_and_explain_cli_and_api(hub, two_agents, monkeypatch, capsys):
    from memhub import cli

    a, b = two_agents
    for i in range(55):
        hub.remember(a, f"独立背景备忘第{i}条：版本归档文件记录", scope="user")
    target_id = hub.remember(a, "Cordis 框架使用层级时空节点组织长期记忆", scope="user", memory_type="fact")["memory_ids"][0]

    # Default hub.recall stays ungated for explicit broad search
    assert hub.recall(b, "版本 文件")["items"]
    # Gated + explain matches online hook_recall behaviour and exposes full diagnostics
    noisy = hub.recall(b, "你现在是什么模型什么版本", gated=True, explain=True)
    assert noisy["items"] == []
    assert "explain" in noisy and noisy["explain"]["query_keys"]["rare"] == []

    explained = hub.recall(b, "Cordis 框架怎么组织长期记忆", gated=True, explain=True)
    assert explained["items"] and explained["items"][0]["memory"]["id"] == target_id
    assert "signals" in explained["items"][0] and "cordis" in explained["explain"]["query_keys"]["rare"]

    rc = cli.main(["--home", str(hub.home), "recall", "Cordis 框架怎么组织长期记忆", "--explain"])
    out = capsys.readouterr().out
    assert rc == 0 and "专有词(rare)" in out and target_id in out



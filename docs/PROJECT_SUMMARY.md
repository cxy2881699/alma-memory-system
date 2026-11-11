# Agent Memory Hub 项目说明

> 版本：0.3.0 · 更新：2026-11-04 · 定位：个人源码公开 Alpha（CC BY-NC 4.0，不允许商用）

本文面向维护者和贡献者，说明代码如何组织、关键设计为什么这样做，以及哪些地方还需要真实环境验证。使用方法见 [README](../README.zh-CN.md)，范围见 [MVP_SCOPE](MVP_SCOPE.md)。

## 1. 一句话设计

每台设备运行一个 Hub。各 Agent 通过 Hook 或插件在每轮开始前取回记忆、结束后交回这一轮。Hub 把对话原样存进用户的 Git 仓库，再异步理解成带证据、连着实体的记忆，每晚整理一次。本机 Neo4j 是工作库（图、向量、全文），负责效果和速度；Git 是完备档案，负责同步和迁移，Neo4j 随时可从它重建。

## 2. 代码结构

```text
memhub/
├── app.py            HTTP 服务：Agent 接口（Bearer Token）+ 本机管理接口；后台 worker
├── hub.py            门面：身份、项目、每轮召回/捕获、同步调度、模型配置、状态与诊断
├── cognitive.py      写入时理解：捕获入库、抽取与五种动作、显式记忆、修订/弃用级联/撤销、睡眠整理
├── recall.py         打分、过滤、注入格式（<memory_context>）、深度回忆
├── text.py           中英混合分词、相关度、注入内容剥离
├── graph.py          Neo4j 工作库：记忆、原始对话、实体、经历节点；ABOUT、SUPPORTED_BY、REL、NEXT（会话时间线）、
│                     INCLUDES / LEARNED / PRECEDES（经历）、RELATES（实体关系）；向量与全文索引；从 Git 重建
├── neo4jd.py         本机 Neo4j 的安装（Docker 或下载 Neo4j + Java 21）、启停、健康检查、连接已有实例
├── entities.py       实体名称规范化、确定性 ID、文本中的别名链接
├── index.py          内置 SQLite 索引，接口与 graph.py 相同；Neo4j 不可用时兜底，也用于单元测试
├── repository.py     Git 仓库读写、跨进程写锁、带作者的提交、pull/push
├── projects.py       按文件夹识别项目、手动归并、文件夹隐私标记
├── transcripts.py    Claude Code / Codex / Cursor 对话记录解析
├── model_gateway.py  OpenAI 兼容 API 与借用 Agent 命令行两种模型；预设、预算、脱敏
├── runtime.py        本机运行时：配置、密钥、任务队列、投递记录、对话读取进度、清理
├── hook.py           每轮 Hook 客户端（仅标准库，启动快，失败不影响 Agent）
├── integrations.py   各 Agent 的 Hook / 插件配置写入与移除（先备份）
├── service.py        开机自启（launchd / systemd --user）
├── lifecycle.py      备份、恢复、诊断
├── defaults.py       全部默认设置
├── cli.py            mem 命令行与 setup 向导
├── prompts/          默认抽取、整理提示词（用户可覆盖）
├── plugins/          OpenClaw 插件、DeepSeek Harness 捕获插件
└── static/           本地管理页
```

## 3. 关键流程

**每轮召回**（`hub.hook_recall`）：去掉注入内容 → 按 `cwd` 识别项目 → 在"当前项目 + 个人空间 + 该 Agent 私有空间"里三路检索：全文、向量（提问向量最多等 1.2 秒）、图（提问中链接到的实体 → 关于它们的记忆）→ 多路命中加权 → 低于相关度阈值的丢弃，本会话 24 小时内给过的跳过 → 按字符预算组装，必要时附上尚未整理的原始对话 → 记录投递。Cursor 使用"准备"模式，由下一次工具调用的 Hook 取走。

**每轮捕获**（`hub.capture_transcript` / `capture_turns`）：解析对话记录，只取新增且完整的轮次 → 密钥脱敏 → 写入 `events/`，以 `agent@device` 为作者提交 → 放入抽取队列。

**写入时理解**（`cognitive.extract`）：三路召回与本轮相关的 top-k 记忆，并把本轮提到的已有实体一起交给模型 → 模型返回动作和涉及的实体 → 主程序校验逐字证据、目标 ID、推断必须带条件、实体名必须出现在本轮原文 → 实体按"同类型 + 名称或别名相同"复用，否则新建 → 先写 Git 并提交，再写 Neo4j，最后记录水位。没有可记内容的轮次不单独提交。

**经历与实体关系**（`cognitive._apply_episode` / `_apply_relations`）：每轮抽取可以开始一段经历或为进行中的经历追加一步（步骤必须有逐字依据；私密对话不会往共享经历里写字）；实体关系只能连接本轮出现或已有的实体，`replaces_previous` 会结束同谓语下被替换的旧关系。

**睡眠整理**（`cognitive.consolidate`）：每天在设定时间，对上次整理后变化的记忆及其相关记忆、以及刚结束的经历，执行合并、提炼（层级 = 来源最高层级 + 1）、过期、矛盾、复核，结果作为一次提交，然后推送。

**弃用**：记忆标为已弃用；由它整合出的记忆，来源全部失效则一起弃用，部分失效则标为待复核，交给下一次整理判断。弃用一段原始对话同理。撤销是生成一个恢复到上一版本的新版本。

## 4. 设计取舍

| 取舍 | 原因 |
|---|---|
| Hook 而不是 MCP 作为主路径 | 记忆要在每轮自动出现，不能依赖 Agent 主动调用 |
| 本机 Neo4j 做工作库，Git 做档案 | 效果和速度靠图、向量、全文在本机一次完成；Git 只负责存全和带走，不参与实时检索。图、向量、全文放在同一个引擎里，组件最少 |
| 写入先 Git 后 Neo4j，按水位补齐 | Git 提交成功即不丢；Neo4j 写失败或进程崩溃时，下次启动发现水位落后就从 Git 重建 |
| 全文索引用预分词 + 空格分析器 | 与内置 SQLite 索引共用同一套中英分词和相关度，换存储不改变召回结果 |
| 实体名必须出现在本轮原文 | 防止模型凭空造实体；消歧先只做"同类型 + 同名/别名"，拿不准时宁可新建也不错误合并 |
| 向量按文本缓存在本机 | 重建 Neo4j 或换设备时向量从缓存载入，不重复计费 |
| 每轮召回最多等向量 1.2 秒 | 方舟向量接口复用连接约 0.5 秒、新建连接 1 秒以上且偶有长尾；超时的结果在 Agent 下一次调用工具时送达，后台定时保温连接 |
| 没有模型就不形成记忆 | 规则抽取会把闲聊记成记忆，噪音比没有记忆更糟 |
| 原始对话进入 Git | 换设备 clone 即得全部记忆，深度回忆可回到原文；入库前脱敏，提供文件夹隐私标记 |
| 只弃用不删除 | 记忆的形成与修正都可追溯；唯一例外（误存密钥）需要改写 Git 历史 |
| 每轮一次提交，作者为 `agent@device` | 用 Git 原生能力回答"谁在什么时候学到了什么" |
| 跨进程写锁 | Hub 服务与 `mem` 命令可能同时写同一个仓库 |

## 5. 测试

```bash
pip install -e '.[dev]'
python -m pytest
```

测试覆盖身份与项目隔离、中英文召回、五种写入动作、实体抽取与复用、图召回、整理与弃用级联、撤销与重建、对话记录捕获与暂存补交、各 Agent 的 Hook 格式、HTTP 接口与 Host 校验、模型网关（含借用命令行）、隐私标记、脱敏、写锁、诊断、备份恢复。模型调用一律用假模型或模拟 HTTP。

默认测试跑在内置 SQLite 索引上。`tests/test_graph.py` 需要一个**可以清空**的 Neo4j（会删除其中全部数据，不要指向正在使用的实例）：

```bash
MEMHUB_TEST_NEO4J_URI=bolt://127.0.0.1:7697 MEMHUB_TEST_NEO4J_PASSWORD=... python -m pytest tests/test_graph.py
```

## 6. 尚需真实环境验证

- Codex 的 `hooks.json` 格式与 `/hooks` 信任流程；`codex exec -` 从标准输入读取提示词。
- Cursor `stop` 事件是否提供对话记录路径（未提供时依赖后台扫描补捕获）。
- DeepSeek Harness 捕获插件读取的事件字段。
- `claude -p` 作为模型时的输出格式与耗时。
- 真实 GitHub 私有仓库的推送、第二台设备恢复。
- launchd / systemd 开机自启在不同系统版本上的表现。

## 7. 已知限制

- 多设备同时修改同一条记忆时不自动合并，出现冲突时保留本地修改并在管理页与会话开始时提示。
- 相关度阈值等参数基于少量样例设定，需要用真实使用数据调整（`mem config set recall.min_relevance`）。
- Windows 下写锁只在进程内生效，也没有开机自启，也不能自动安装 Neo4j（需 Docker 或 `mem db connect`）。
- Neo4j 落后时目前是从 Git 全量重建，个人规模下几秒内完成；数据量很大时应改为按提交增量导入。
- Hub 启动时 Neo4j 不可用会退回 SQLite 索引，Neo4j 恢复后需重启 Hub 才切回。
- Neo4j 常驻约 1–1.5 GB 内存。

<div align="center">

# Alma 记忆系统

[![License: CC BY-NC 4.0](https://img.shields.io/badge/License-CC%20BY--NC%204.0-lightgrey.svg)](https://creativecommons.org/licenses/by-nc/4.0/)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![Version](https://img.shields.io/badge/version-0.3.0-green.svg)](https://github.com/cxy2881699/alma-memory-system/releases)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

**Memory is the soul of an agent.**

一份记忆，给你所有的 AI Agent —— 本机优先、图谱驱动、存在你自己的 GitHub 里。

[English](README.md) | 简体中文

</div>

---

周一你在 Claude Code 里定了一个方案，周二 Codex 又来问你一遍，周三 Cursor 把上周修过的坑又踩了一次。每个 Agent 都从零开始，每个 Agent 的记忆都只归它自己。

Alma 让它们共用同一份记忆。每轮对话开始前，与*这个问题*相关的记忆会自动放进 Agent 的上下文；每轮结束后，值得长期保留的内容会被理解、和已有记忆关联起来再保存。你的工作方式不用变，Agent 也不需要"记得去查"。

## 解决什么问题

| 你可能遇到过 | Alma 怎么做 |
|---|---|
| 每开一个新会话，都要重新介绍项目、技术栈和你的习惯 | 决定、约定和偏好在每个 Agent 的每一轮开始前自动召回 |
| 在 Claude Code、Codex、Cursor 之间切换，就是三份互不相通的记忆 | 每台电脑一个 Hub，所有接入的 Agent 读写同一份记忆 |
| Agent 反复踩上周已经解决的坑 | 经验以"在什么情况下、出了什么问题、怎么解决"的形式保存，遇到类似情况会被带出来 |
| 自带的记忆越堆越多，重复、过时 | 写入前先查相关旧记忆，选择确认、更新、取代或存疑，而不是一味追加；每晚整理合并重复、标记过期 |
| 记忆工具是黑盒，看不到也改不了 | 本地控制台能看到每轮捕获的对话、从中提取了什么、给哪个 Agent 召回了什么；任何一条都能纠正或撤销 |
| 记忆被锁在某个厂商的云上 | 全部以可读文件存在你自己的 Git 仓库里，换电脑（甚至换系统）凭仓库即可恢复 |
| 两个项目的记忆串在一起 | 按 Agent 所在的文件夹识别项目，项目记忆只在本项目内可见 |

## 适合谁

同时使用多个 AI 编程 Agent，或者在很多会话、很多项目里使用同一个 Agent 的个人开发者和爱好者。比如：

- **隔几周才回来写的副业项目**："支付当时选的哪家、为什么？"还没问完，答案已经在上下文里了。
- **多个 Agent 同写一个代码库**：Claude Code 设计接口、Codex 写数据迁移、Cursor 改界面，彼此都知道对方定了什么。
- **漫长的排障过程**：那个偶发失败的测试、那个 Docker 网络问题的解决办法，连同它适用的条件一起被记住。
- **个人习惯**："回复用中文""用 pnpm 不用 npm""提交信息写英文"——说一次，处处生效。
- **两台电脑**：在笔记本上写，回家在 Mac mini 上接着写，记忆通过你的私有 GitHub 仓库跟过去。
- **自己开发的 Agent**：两个 HTTP 接口，就能和其他 Agent 共用同一份记忆。

## 能力

**每一轮都有记忆，不依赖工具调用**
- 通过 Hook 和插件在每轮开始前召回、结束后捕获，支持 Claude Code、Codex、Cursor、OpenClaw、DeepSeek Harness；不需要 Agent 主动决定去调用工具。
- 召回区分项目、同一会话内不重复、控制在字数预算内；晚到的结果（例如向量请求较慢）会在 Agent 下一次调用工具时补上。
- 深度回忆（"当时原话怎么说的……"）会沿着证据回到原始对话。

**记得对，而不只是记得多**
- 写入时理解：每一轮都会和图、向量、全文三路找到的相关旧记忆比较，由模型选择*新增 / 确认 / 更新 / 取代 / 存疑*。每条记忆都带逐字引用作为证据，推断必须写明适用条件。
- 实体与关系：记忆会连到它涉及的人、项目、模块、工具上，实体之间还会记下"张伟 负责 首页""支付服务 依赖 Polar"这样带起止时间的关系；关系变了旧的会结束而不是被删掉。问到"Polar"，即使字面不同，也能带出和 Polar 相关的决定和故障。
- 经历（过程记忆）：排查一个 bug、完成一次发布、推进一段剧情，这类跨越多轮甚至多个 Agent 的事会被记成一段"经历"——目标、按顺序的每一步（都有原话为证）、结果。下次遇到类似的事，Agent 拿到的是完整过程，而不是零散的结论。
- 时间：同一会话的对话按先后串起来；"上周做了什么""最近 3 天的进展"这类问题会按时间段召回。
- 每晚"睡眠整理"：合并重复、提炼跨会话的认识（也会从一段完成的经历中沉淀经验，并能在认识之上再提炼更高层的规律）、让已完成的计划过期、标出矛盾、复核来源被弃用的记忆。
- 只弃用不删除：弃用一个来源，会沿来源链把由它得出的记忆一并弃用或标为待复核；任何修改都可以撤销。

**本机运行，快，看得见**
- 本机 Neo4j（自动安装和管理）同时承载图、向量索引和全文索引，召回是一次本机查询，不走云端。
- 中英文都行：中英混合分词负责人名、错误码这类精确词；多模态向量（例如火山方舟 `doubao-embedding-vision`）负责换种说法、换种语言。
- 本地控制台 `http://127.0.0.1:8787/admin`（见下文）。

**属于你**
- 你自己的 Git 仓库是完整档案：原始对话、记忆、每个版本、实体都在里面。每次变化都是一次提交，作者是 `agent@device`（例如 `claude-code@macmini`），`git log` 就能回答"谁在什么时候学到了什么"。
- 按文件夹设置隐私：完全不捕获，或只留在本机、绝不发给远程模型。
- 模型可以用 API Key（火山方舟、DeepSeek、通义千问、OpenAI、Ollama 及任意 OpenAI 兼容服务），也可以借用你的 Claude Code / Codex 订阅。

## 本地控制台

打开 <http://127.0.0.1:8787/admin>（或运行 `mem ui`），只接受本机访问。

| 页签 | 能看到、能做什么 |
|---|---|
| 概览 | 记忆数、已接入 Agent、待办任务、模型调用与 Token；Neo4j 状态（实体数、向量数、是否已追上 Git）；同步状态 |
| 记忆 | 搜索；打开一条记忆查看证据、原始对话、涉及的实体和全部版本；纠正、弃用、撤销 |
| 活动 | **对话**：各个 Agent 上传了哪些对话（可按 Agent 筛选，显示每个 Agent 最近一次上传和召回的时间），展开即可看到原文和从中提取出的记忆；**提取**：每次认知提交新增、确认、更新、取代了哪些记忆；**召回**：每一轮给哪个 Agent、针对什么问题注入了哪些记忆 |
| 图谱 | 3D 记忆星图（three.js + 辉光），三种视角平滑切换：**分层**（Agent → 原始对话 → 经历 → 记忆与实体 → 各层整合认识，光点沿提取方向流动）、**时间线**（每个 Agent 一条泳道，对话是串起来的珠子，经历是横跨过程的色带）、**实体关系**（人、项目、模块之间的关系网，连线上写着关系）。点任意节点高亮完整来龙去脉并用一句句话讲清；"按时间回放"看记忆一点点长出来。做游戏的能看到角色与剧情线，做情感陪伴的能看到关于"你"的认识如何形成，做项目管理的能看到决定、待办、负责人和进展 |
| 任务与同步 | 提取队列与错误；立即同步；从 Git 重建 Neo4j |
| 接入 | 已接入的 Agent；为自己开发的 Agent 生成凭据 |
| 设置 | 四类外部连接一站配好并测试：大模型与向量模型（预设一键配置，或任意 OpenAI 兼容服务，提取 / 整理 / 向量分别指定）、GitHub 记忆仓库（保存地址、测试连通、立即同步）、Neo4j（状态、启动、连接已有实例并热切换） |
| 维护 | 备份和可操作的诊断 |

## 技术架构

```mermaid
flowchart LR
    subgraph Agents["你的 Agent"]
        CC["Claude Code"]
        CX["Codex"]
        CU["Cursor"]
        OC["OpenClaw"]
        DS["DeepSeek Harness"]
        GA["自己开发的 Agent"]
    end

    subgraph Hub["Memory Hub · 每台设备一个 · 127.0.0.1:8787"]
        direction TB
        AD["适配层<br/>Hook · 插件 · HTTP"]
        RC["每轮召回<br/>全文 + 向量 + 图<br/>区分项目 · 控制预算"]
        CP["捕获<br/>原始对话 · 密钥脱敏 · 离线暂存"]
        CG["写入时理解<br/>实体 · 证据 ·<br/>新增 / 确认 / 更新 / 取代 / 存疑"]
        SL["每晚睡眠整理<br/>合并 · 提炼 · 过期 · 复核"]
        MG["模型网关<br/>API Key 或借用 Agent 命令行"]
        UI["本地控制台"]
    end

    N4[("Neo4j 工作库<br/>图 · 向量索引 · 全文")]
    GR[("Git 仓库<br/>完整档案")]
    GH[("GitHub<br/>私有仓库")]
    D2["你的其他设备"]

    Agents -- "每轮开始前" --> AD
    AD -- "记忆上下文" --> Agents
    Agents -- "每轮结束后" --> AD
    AD --> RC
    AD --> CP
    RC --> N4
    CP --> GR
    CP --> CG
    CG --> MG
    SL --> MG
    CG --> GR
    CG --> N4
    SL --> GR
    GR -- "重建 / 补齐" --> N4
    UI --> N4
    GR <-- "每 4 小时拉取 · 每天推送" --> GH
    GH <--> D2
```

### 两个存储，各管一件事

| 存储 | 存什么 | 负责什么 |
|---|---|---|
| **Neo4j**（本机） | 记忆、原始对话节点、实体及其关系；向量索引；全文索引 | 工作库。抽取时查旧记忆、每轮召回都在这里完成，一次本机查询 |
| **Git 仓库** | 原始对话、记忆、每个版本、实体、认知提交、弃用记录 | 档案。可读、可 diff、通过 GitHub 同步；Neo4j 里的一切都能从它重建。召回从不读它 |

写入先落 Git、再写 Neo4j，并用水位记录 Neo4j 已追到哪个 Git 提交。Neo4j 漏写（崩溃、重启）时，Hub 启动会从 Git 补齐。Neo4j 不可用时，Hub 改用内置 SQLite 索引继续工作（只有全文检索），控制台和 `mem doctor` 会提示。

### 一轮对话里发生了什么

```mermaid
sequenceDiagram
    autonumber
    participant U as 你
    participant A as Agent（如 Claude Code）
    participant H as Memory Hub
    participant N as Neo4j
    participant G as Git 仓库
    participant M as 模型

    U->>A: 提问
    A->>H: Hook：recall（提问、会话、文件夹）
    H->>N: 全文 + 向量 + 提问中的实体 → 相关记忆
    H-->>A: <memory_context> … </memory_context>
    A->>U: 结合记忆回答
    A->>H: Hook：capture（对话记录）
    H->>G: 提交原始对话（作者：agent@device）
    Note over H,M: 后台进行
    H->>N: 取本轮相关的旧记忆和已知实体
    H->>M: 本轮对话 + 相关记忆 + 已知实体
    M-->>H: 动作、实体、逐字证据
    H->>H: 校验证据与实体，解析实体
    H->>G: 认知提交（记忆、版本、实体）
    H->>N: 应用同样的变化，推进水位
```

### 记忆图谱

```mermaid
flowchart LR
    E1["Event<br/>一轮原始对话"]
    M1["Memory<br/>决定 · 约定 · 偏好 ·<br/>事实 · 经验 · 待办"]
    C1["整合记忆<br/>跨会话的认识"]
    N1["Entity<br/>人 · 项目 · 模块 ·<br/>工具 · 组织 · 概念"]
    M2["Memory"]
    M1 -- "SUPPORTED_BY<br/>（逐字引用）" --> E1
    M1 -- "ABOUT" --> N1
    M2 -- "ABOUT" --> N1
    C1 -- "derived_from" --> M1
    C1 -- "derived_from" --> M2
    M2 -- "取代 / 矛盾" --> M1
```

- **召回**：提问里出现的实体，带出关于它们的记忆（一跳）；与这些实体共同出现的实体所关联的记忆（两跳）只给其他通路已经找到的记忆加分。多条通路同时命中的排得更靠前。
- **实体解析**：实体名必须出现在本轮原文里；同类型、名称或别名相同的已有实体直接复用，否则新建，其他写法记为别名。
- **弃用**沿 `SUPPORTED_BY` 和 `derived_from` 传播：来源全部失效的记忆被弃用，部分失效的进入待复核。

### 代码结构

```text
memhub/
├── app.py            HTTP 接口（Agent 接口用 Bearer Token，管理接口只限本机）、后台 worker
├── hub.py            门面：身份、项目、每轮召回/捕获、同步、模型、状态、控制台数据
├── cognitive.py      写入时理解、实体解析、版本、弃用级联、撤销、睡眠整理
├── recall.py         三路召回、打分、<memory_context> 格式、深度回忆
├── graph.py          Neo4j 工作库：节点、关系、向量与全文索引、从 Git 重建
├── neo4jd.py         安装并运行本机 Neo4j（Docker，或下载 Neo4j + Java 21），或连接已有实例
├── index.py          内置 SQLite 索引，接口与 graph.py 相同；Neo4j 不可用时兜底，也用于测试
├── entities.py       实体名称规范化、ID、文本中的别名链接
├── repository.py     Git 档案：文件、跨进程写锁、带作者的提交、pull/push
├── embeddings.py     向量客户端（OpenAI 兼容或方舟多模态）与向量缓存
├── model_gateway.py  模型预设、API 与借用命令行两种方式、预算、脱敏
├── projects.py       按文件夹识别项目、隐私标记
├── transcripts.py    Claude Code / Codex / Cursor 对话记录解析
├── hook.py           Agent 运行的 Hook 客户端（只用标准库，出错不影响 Agent）
├── integrations.py   写入和移除各 Agent 的 Hook/插件配置（先备份）
├── cli.py            mem 命令与 setup 向导
├── prompts/          默认抽取、整理提示词（可覆盖）
├── plugins/          OpenClaw 与 DeepSeek Harness 插件
└── static/           本地控制台
```

面向贡献者的更多说明：[docs/PROJECT_SUMMARY.md](docs/PROJECT_SUMMARY.md) · 范围：[docs/MVP_SCOPE.md](docs/MVP_SCOPE.md) · Hook 协议：[docs/HOOK_PROTOCOL.md](docs/HOOK_PROTOCOL.md)。

## 支持的 Agent

| Agent | 每轮召回 | 每轮捕获 | 说明 |
|---|---|---|---|
| Claude Code | ✓ | ✓ | |
| Codex | ✓ | ✓ | 首次需在 Codex 里执行一次 `/hooks` 信任钩子 |
| Cursor | ✓（在 Agent 第一次调用工具时送达） | ✓ | Cursor 不允许在发送前注入 |
| OpenClaw | ✓ | ✓ | 插件 |
| DeepSeek Harness | ✓ | ✓（实验性） | 需要在 profile 里加两行，`mem connect dsh` 会打印出来 |
| 其他 | 自行接入 | 自行接入 | 见 [Hook 协议](docs/HOOK_PROTOCOL.md) |

## 快速开始

需要 Python 3.12+ 和 Git，Neo4j 会自动安装。

```bash
git clone https://github.com/cxy2881699/alma-memory-system.git
cd alma-memory-system
python3.12 install/bootstrap.py ~/.agent-memory
~/.agent-memory/.venv/bin/mem setup
```

`mem setup` 会分六步引导你：

1. **设备名称**：会出现在每条记忆的来源里，例如 `macmini`。
2. **理解记忆用的模型**：
   - 火山引擎方舟：一个 Key 同时配好抽取模型（`deepseek-v4-1-flash`）和多模态向量模型（`doubao-embedding-vision`）。
   - DeepSeek、通义千问、OpenAI：粘贴 API Key 即可；通义千问和 OpenAI 预设自带向量模型。
   - Ollama：免费的本机模型。
   - 借用 Claude Code 或 Codex 订阅：不需要 Key，但会消耗订阅额度。
   - 暂不配置：对话照常保存，配置模型后自动补处理。
3. **接入 Agent**：自动检测已安装的 Agent 并写好钩子，改动前都会先备份。
4. **GitHub 记忆仓库**：建议新建一个空的私有仓库，也可以以后再配。
5. **本机 Neo4j**：有 Docker 就用容器；没有则把 Neo4j Community 和 Java 21 运行时下载到 `~/.agent-memory/runtime`（约 300 MB，只需一次，不需要管理员权限），由 Hub 负责启停，只监听 `127.0.0.1`。已经有 Neo4j 的，可以改用 `mem db connect --uri bolt://…`。
6. **启动服务**：默认设为开机自启（macOS 用 launchd，Linux 用 systemd）。

重启已接入的 Agent 即可。问一句和之前项目有关的问题验证一下，再打开控制台，就能看到这一轮被捕获、理解、召回的全过程。

## 日常使用

大多数时候什么都不用做。需要时：

```bash
mem ui                            # 打开本地控制台
mem recall "支付方案"             # 看看记住了什么
mem remember "回复一律用中文"
mem show <记忆ID>                 # 证据、原始对话、涉及的实体、全部版本
mem correct <记忆ID> "正确内容"
mem forget <记忆ID>               # 弃用：历史保留，可以撤销
mem undo <记忆ID>                 # 撤销上一次修改
mem forget-event <事件ID>         # 弃用一段原始对话，以及只由它得出的记忆
mem cleanup meta                  # 列出"检索无命中"这类关于记忆系统自身的记录，写入待确认文件
mem cleanup meta --apply <文件>   # 确认后弃用文件里剩下的条目
mem projects                      # 查看项目
mem status
mem doctor                        # 可操作的诊断，例如"某个 Agent 的捕获钩子可能失效"
mem db status                     # Neo4j 状态、向量与实体数量、是否已追上 Git
mem db install|start|stop         # 安装（或重装）、启动、停止本机 Neo4j
mem rebuild [--vectors]           # 从 Git 重建 Neo4j（向量从缓存载入，不重复调用模型）
mem service install|uninstall     # 开启或关闭开机自启
```

## 项目与隐私

项目按 Agent 所在的文件夹自动识别。在同一个文件夹打开的 Agent 共享这个项目的记忆，不同项目互相看不到。按以下顺序，第一条匹配的规则生效：

1. 当前或上级文件夹里的 `.agent-memory.json`，例如 `{"project": "my-shop"}`。
2. 否则看 Git 仓库；有远端地址时，不同电脑上的同一个仓库会被认作同一个项目。
3. 否则就是这个文件夹本身；子文件夹会归入已知的上级项目。

跨项目都适用的个人偏好会进入个人空间，在所有项目里可用。第二台电脑上的普通文件夹可以用 `mem projects attach <项目ID> <文件夹>` 归入已有项目。

在任意文件夹的 `.agent-memory.json` 里加上 `privacy` 字段（放在用户主目录下则对其下所有文件夹生效）：

| 取值 | 效果 |
|---|---|
| `"off"` | 不捕获这个文件夹里的对话，召回照常；该目录默认只用本机 embedding |
| `"local"` | 对话只留在本机：不推送、不发给远程模型；只有本机模型会处理捕获，语义召回也只使用本机 embedding |

`local`/`off` 目录默认 `"embedding": "local"`：没有配置本机 embedding 时，召回会跳过向量路，仍使用全文、实体、时间和经历匹配，不会把提问或记忆正文发给远程向量服务。需要完整语义召回又接受风险时，可以在标记里显式写 `"embedding": "remote"`；写 `"skip"` 则完全关闭该目录的向量召回。

显式 `mem remember` 不受捕获开关限制：在 `local`/`off` 目录里仍然会写入，但默认写进本机 `private_memories/`，不推送；加 `--share` 才写入可同步的记忆仓库。私有记忆在本机照常可搜，只是不会跨设备同步。

## 记忆仓库里有什么

```text
events/<agent@device>/<会话>/    原始对话（从不改写）
memories/                        当前记忆
revisions/<记忆ID>/              每条记忆的每个版本
entities/                        人、项目、模块、工具等实体（图节点）
episodes/                        经历：目标、按顺序的步骤、结果
relations/                       实体之间的关系与起止日期
commits/                         认知提交记录
deprecations/                    被弃用的来源
projects/  agents/               项目与 Agent 身份（不含令牌）
```

- **换新设备**：运行 `mem setup` 时填同一个仓库地址，会拉取全部内容并据此重建本机 Neo4j。
- **同步**：启动时和每 4 小时拉取一次，每晚整理后推送；`mem sync` 可随时手动同步。
- **可迁移**：格式是带版本文件的普通 JSON，其他工具可以直接读取或导入。

## 配置

开箱即用，所有默认值都可以修改：

```bash
mem config show                       # 全部设置
mem config set recall.max_items 6     # 每轮最多注入几条记忆
mem config set consolidate.hour 2     # 每晚整理的时间（本地小时）
mem prompts export                    # 把抽取、整理提示词复制到 ~/.agent-memory/prompts/ 供修改
mem model presets                     # ark、deepseek、qwen、openai、ollama、claude-cli、codex-cli
mem model use ark --key <你的Key>     # 一步配好抽取模型和向量模型
mem model embedding <提供方> <模型>
mem model test embedding
# 可选：指代和回溯类问题（"上次那个报错"）先改写再检索；不配置时召回行为不变
mem model route rewrite_expand   ark qwen3-8b-20250429
mem model route rewrite_classify ark qwen3-0-6b-20250429   # 可选的前置分类，省掉不必要的改写
```

## 接入自己的 Agent

```bash
mem connect generic --name my-agent
```

每轮开始前调用 `POST /v1/hook/recall`，结束后调用 `POST /v1/turns`。详见 [docs/HOOK_PROTOCOL.md](docs/HOOK_PROTOCOL.md)。如果 Agent 没有 transcript 文件可解析，直接把这一轮文本用 `text_content` 提交到 `POST /v1/hook/capture`，不需要写 parser。

## 安全

- 管理接口和控制台只监听 `127.0.0.1` 并校验 `Host` 头，网页无法通过 DNS 重绑定访问。远程管理需要 `~/.agent-memory/admin-token` 中的令牌；令牌泄露后运行 `mem admin-token rotate`，旧令牌立即失效。
- Neo4j 只监听 `127.0.0.1`，密码随机生成，保存在 Hub 的本机密钥存储中。
- 模型 Key 和 Agent 令牌只留在本机，不会进入记忆仓库。
- 常见密钥格式（API Key、Bearer Token、私钥）会在进入记忆仓库、模型请求和召回日志前被脱敏。脱敏是模式匹配，不能保证识别所有敏感内容。
- Hub 服务和 `mem` 命令共用跨进程写锁。
- 借用 Agent 命令行作为模型时，该进程带 `MEMHUB_DISABLE=1` 运行，它自己的钩子不会捕获抽取提示词。
- 普通 Git 历史无法保证从已被 clone 或 fork 的副本中删除内容。

## 状态与路线图

个人源码公开 Alpha（0.3），已在 macOS 上用 Claude Code 和 Codex 完成端到端验证。

接下来：更细的实体消歧（激活度与共现）、图片记忆、从纠正中自动沉淀经验、大规模数据下图谱的分批加载。

Neo4j Community 采用 GPLv3 许可证，本项目不捆绑它，由安装器在你的电脑上下载。

## 许可证

[知识共享 署名-非商业性使用 4.0 国际（CC BY-NC 4.0）](LICENSE)

允许在署名的前提下为非商业目的使用、修改和分发；不允许商用。随项目分发的第三方组件沿用其原有许可证，见 `memhub/static/vendor/THREE_LICENSE`。

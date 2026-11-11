<h2 id="how-to-read">使用本手册之前</h2>

Alma（Alma Memory System）是一个跑在你电脑上的记忆中心：Claude Code、Codex、Cursor、OpenClaw、DeepSeek Harness，以及你自己写的 Agent，都可以在每一轮对话开始前拿到同一份相关记忆，在对话结束后把值得留下的内容写回去。

这份手册写给第一次接触 Alma 的人。你不需要读代码，也不需要记住所有命令。你只需要知道三件事：**它现在是否正常、记忆在哪里、出问题时先看什么**。

<div class="callout tip" markdown="1">
<div class="callout-title">本手册默认你有一个可以操作电脑的 Agent</div>
书中的很多步骤都可以直接交给 Claude Code、Codex 或其他能执行命令的 Agent。看到 <span class="chip chip-agent">交给 Agent</span> 标记的方块，把整段提示词复制给它即可。涉及删除、改历史、推送远端、泄露密钥这类不可逆操作时，手册会明确写出“先确认”。
</div>

**三种读法**

| 你的情况 | 从这里开始 |
|---|---|
| 还没安装 | 第 2 章，按顺序做完，再用验收清单确认 |
| 已经能打开控制台，但不知道每一页是做什么的 | 第 3 章，对照 13 张截图逐页看 |
| 某件事不对劲 | 第 11 章的故障排查矩阵，先定位再修复 |
| 想让 Agent 自己修 | 第 13 章，复制提示词，并遵守审批边界 |

**书中的约定**

- 所有命令都在终端执行。先执行一次 `export PATH="$HOME/.agent-memory/.venv/bin:$PATH"`，之后就可以直接用 `mem`。
- `<记忆ID>`、`<会话ID>` 这类尖括号表示要替换成你自己的值，不要原样输入。
- 截图来自一个隔离的演示环境，数据全部是虚构的，右下角有 `DEMO · 虚构演示数据` 标记。控制台界面目前只有中文，英文版手册沿用同一批截图，并在图注中注明这一点。
- 文中出现的 `studio-mac`、`claude-code@studio-mac` 等都是演示设备名，不是你的真实设备。

**版本说明**：本手册对应 Alma 0.3 alpha（2026 年 11 月）。产品仍在快速迭代，界面文字和命令参数可能略有变化；以 `mem --help` 和实际控制台为准。

<h2 id="ch-1">1 认识 Alma：它到底替你做了什么</h2>

### 1.1 一个具体的麻烦

周一，你在 Claude Code 里定下“支付用 Northpay，因为它的 webhook 支持签名校验”。周二，你打开 Codex 写退款接口，它不知道这件事，于是又问你一遍。周三，Cursor 改前端，把已经废弃的 Stripe 又接了回来。

问题不在于 Agent 不聪明，而在于**每个 Agent 的记忆是各自孤立的，而且大多数时候根本不会主动去查**。Alma 的做法是：不改变你使用 Agent 的方式，在每一轮对话的前后自动完成“取回”和“归档”。

### 1.2 一轮对话里发生的事

1. 你在 Agent 里输入一句话。
2. Agent 的 Hook 在发送前调用本机的 Memory Hub：把这句话、当前文件夹、会话 ID 交给它。
3. Hub 在本机的 Neo4j 里做三路查找：全文、向量、实体关系。命中的记忆被压缩成一段 `<memory_context>`，放回 Agent 的上下文。
4. Agent 结合这些记忆回答你。
5. 对话结束后，Hook 把这一轮原文提交给 Hub。Hub 先把它写进 Git 仓库，再在后台让模型判断：这句话里有没有值得长期保留的内容？应该新增、确认、更新、取代还是存疑？
6. 模型给出的每条记忆都必须带一句**原文逐字引用**作为证据。Hub 校验证据、解析实体，然后写回 Git 和 Neo4j。
7. 每晚，Hub 做一次“睡眠整理”：合并重复、提炼跨会话的认识、让过期的待办失效、标出互相矛盾的记忆。

<div class="callout tip" markdown="1">
<div class="callout-title">为什么“自动”很重要</div>
如果记忆依赖 Agent 主动调用工具，那么它忙起来就会忘记。Alma 把召回放在 `UserPromptSubmit`、捕获放在 `Stop`，这两件事不占用 Agent 的注意力，也不需要它“记得去查”。
</div>

### 1.3 两个存储，各管一件事

Alma 同时使用两个本地存储。理解这一点，后面的故障排查会容易很多。

| 存储 | 里面有什么 | 作用 | 丢了会怎样 |
|---|---|---|---|
| **Git 仓库** `~/.agent-memory/repository` | 原始对话、当前记忆、每个历史版本、实体、经历、弃用记录 | 完整档案，可读、可 diff、可推送 GitHub | 真正的数据丢失，需要备份恢复 |
| **Neo4j** 本机图数据库 | 记忆、对话、实体及其关系；向量索引；全文索引 | 工作库，负责快速召回和关联 | 可以从 Git 重建，不丢数据 |

写入顺序永远是“先 Git，后 Neo4j”，并记录 Neo4j 已经追到哪个 Git 提交。Neo4j 崩溃或漏写时，Hub 启动会自动从 Git 补齐。Neo4j 完全不可用时，Hub 会退回内置 SQLite 索引继续工作，但只有全文检索，没有图关联和向量召回。

### 1.4 一条记忆长什么样

一条记忆不只是“一句话”。它至少包含：

- **类型**：决定、约定、偏好、事实、经验、待办、事件、整合认识。
- **空间**：`user/shared`（个人空间，所有项目可见）、`project/<项目ID>`（只在本项目可见），或某个 Agent 的私有空间。
- **状态**：有效、存疑、待复核、已被取代、已弃用。
- **证据**：一段原始对话中的逐字引用，以及它来自哪个事件、第几轮。
- **实体**：这条记忆涉及的人、项目、模块、工具。
- **版本**：每次修正都会生成新版本，旧版本保留，可以撤销。
- **适用条件**：推断出来的经验必须写明“在什么情况下成立”。

<div class="callout warn" markdown="1">
<div class="callout-title">一个常见误解</div>
Alma 不是“把所有聊天记录塞进上下文”。它只注入与当前问题相关、且在当前项目空间内的少量记忆（默认最多 8 条、2400 字符）。原始对话留在 Git 里，供你追溯证据，不会每轮都发给模型。
</div>

### 1.5 你什么时候需要动手

大多数时候不需要。只有这几种情况值得打开控制台：

- 记忆记错了、过时了，或者把 Agent 的操作误记成了你的偏好。
- 两个项目串味了，或者隐私目录仍在被捕获。
- 换了模型、换了电脑、换了 GitHub 仓库。
- `mem doctor` 报告了警告。
- 你想知道“它到底记住了什么”。

<h2 id="ch-2">2 安装与第一次配置</h2>

### 2.1 开始前的检查

| 项目 | 要求 | 怎么确认 |
|---|---|---|
| 操作系统 | macOS 或 Linux（本手册以 macOS 为主） | `uname -s` |
| Python | 3.12 或更高 | `python3.12 --version` |
| Git | 已安装 | `git --version` |
| 磁盘 | 至少 2 GB 空闲（Neo4j 运行时约 300 MB） | `df -h ~` |
| 网络 | 能访问 GitHub；如果用云端模型，还要能访问模型服务 | `curl -I https://github.com` |
| 已安装的 Agent | Claude Code / Codex / Cursor / OpenClaw / DSH 任选 | 见第 5 章 |

Python 3.12 不存在时，macOS 可以用 Homebrew：`brew install python@3.12 git`；Ubuntu/Debian 用 `sudo apt install python3.12 python3.12-venv git`。如果这些前置条件不满足，把 2.2 的提示词交给 Agent，它会先检查再安装。

### 2.2 让 Agent 完成安装

<div class="callout agent" markdown="1">
<div class="callout-title">交给 Agent · 安装并验证 Alma</div>
请在这台电脑上安装并验证 Alma 记忆系统。按下面的顺序做，每一步都先说明你将要执行的命令，再执行；不要使用 sudo 安装 Python 包，不要修改我已有的 Agent 配置而不备份。

1. 检查 `python3.12 --version`、`git --version`、磁盘空间和网络。缺少 Python 3.12 时，用 Homebrew 或系统包管理器安装。
2. 把 `https://github.com/cxy2881699/alma-memory-system.git` clone 到一个临时目录，例如 `~/src/alma-memory-system`。
3. 执行 `python3.12 install/bootstrap.py ~/.agent-memory`。只创建 `~/.agent-memory` 下的虚拟环境和数据目录，不连接任何远端。
4. 先不要运行交互式 `mem setup`。把 `~/.agent-memory/.venv/bin/mem --help` 和 `mem setup --help` 的输出发给我，等我确认模型和仓库信息。
5. 安装完成后运行 `~/.agent-memory/.venv/bin/mem doctor`，把完整 JSON 结果发给我。

约束：不要删除 `~/.agent-memory` 下已有内容；不要 `git push`；不要把任何 API Key 写进命令历史或聊天记录。
</div>

### 2.3 手动安装（四条命令）

```bash
git clone https://github.com/cxy2881699/alma-memory-system.git
cd alma-memory-system
python3.12 install/bootstrap.py ~/.agent-memory
~/.agent-memory/.venv/bin/mem setup
```

`bootstrap.py` 做三件事：创建 `~/.agent-memory/.venv` 虚拟环境、以可编辑模式安装项目、初始化 `~/.agent-memory/repository`（Git 仓库）和 `runtime.db`。它是幂等的，重复运行不会清空已有数据。

安装后把 `mem` 放进 PATH，后面会一直用到：

```bash
export PATH="$HOME/.agent-memory/.venv/bin:$PATH"
# 想永久生效，把这行加到 ~/.zshrc 或 ~/.bashrc
```

### 2.4 `mem setup` 的六步

`mem setup` 可以随时重跑，已填过的值会作为默认值。

**第 1 步：设备名。** 它会出现在每条记忆的来源里，例如 `claude-code@studio-mac`。建议用简短的英文、数字、点、横线；中文会被转成 `agent`。两台电脑不要用同一个名字。

**第 2 步：理解记忆用的模型。** 这是唯一必须现在决定的事。选项如下：

| 选项 | 适合谁 | 说明 |
|---|---|---|
| 火山引擎方舟 | 有方舟 API Key 的用户 | 一个 Key 同时配好抽取模型 `deepseek-v4-1-flash` 和多模态向量 `doubao-embedding-vision`，中文表现好 |
| DeepSeek | 只想要便宜的中文抽取 | 不含向量模型；之后可以单独配向量 |
| 通义千问 / OpenAI | 已有对应 Key | 预设自带向量模型 |
| Ollama | 想完全本地、不花钱 | 需要先安装并运行 Ollama，抽取质量取决于本机模型 |
| 借用 Claude Code / Codex 订阅 | 不想再买 Key | 不需要 Key，但会消耗订阅额度，抽取速度受 CLI 限制 |
| 暂不配置 | 只想先保存对话 | 对话原文照常入库，配好模型后会自动补处理 |

<div class="callout tip" markdown="1">
<div class="callout-title">选“暂不配置”也可以</div>
Alma 会先把原始对话安全地存进 Git，只是不做“理解”。等你以后运行 `mem model use ark --key ...`，积压的任务会被重新处理。不要在还没想好时随便填一个不能用的 Key。
</div>

**第 3 步：接入 Agent。** 安装器会检测本机已安装的 Agent，把 Hook 写进它们的配置文件，并在写入前备份到 `~/.agent-memory/config-backups/<时间戳>/`。可以全部接入，也可以稍后用 `mem connect` 单独接。

**第 4 步：GitHub 记忆仓库。** 建议新建一个**空的私有仓库**。SSH 地址（`git@github.com:你的用户名/alma-memory.git`）最省事，前提是本机 SSH Key 已添加到 GitHub；HTTPS 地址需要本机已配置 Git 凭据。这里只保存地址，真正的拉取和推送由 Hub 在后台做。留空也能用，但换电脑时无法恢复。

**第 5 步：本机 Neo4j。** 有 Docker 就用容器；没有则下载 Neo4j Community 和 Java 21 到 `~/.agent-memory/runtime`（约 300 MB，只需一次，不需要管理员权限）。Neo4j 只监听 `127.0.0.1`，密码随机生成。安装失败不会阻塞使用，Hub 会先用内置索引。

**第 6 步：启动服务。** 推荐设为开机自启（macOS 用 launchd，Linux 用 systemd）。服务只监听 `127.0.0.1:8787`。

### 2.5 第一次验收：按顺序做

不要凭“命令没报错”判断安装成功。按下面顺序验收，任何一步失败都先停下。

```bash
# 1. 服务健康检查，应返回 agent-memory-hub
curl -s http://127.0.0.1:8787/health

# 2. 总体状态，ready 应为 "ready"
mem status

# 3. 可操作的诊断，status 最好是 ok，至少不能有 error
mem doctor

# 4. 数据库状态：store 应为 neo4j，in_sync 应为 true
mem db status

# 5. 隔离自检：不碰真实仓库，检查共享、私有隔离、弃用、撤销、重建
mem selftest
```

然后做一次真正的端到端验证：

```bash
mem remember "我的项目代号是 ORBIT-7，支付使用 Northpay" --scope user
mem recall "我的项目代号是什么"
```

`mem recall` 应该返回包含 `ORBIT-7` 的记忆上下文。再打开 <http://127.0.0.1:8787/admin>，在“记忆”页搜索 `ORBIT-7`，应该能看到这条记忆和它的来源。

最后验证 Agent 本身：

1. 重启 Claude Code（或对应 Agent）。
2. 新开一个会话，说：“请记住：这个项目统一用 pnpm，不要用 npm。”
3. 再开一个全新会话，问：“这个项目用什么包管理器？”
4. 打开控制台“活动”页：应该能看到刚才两轮对话被捕获；第二轮应该能看到召回记录。

<div class="callout check" markdown="1">
<div class="callout-title">安装完成验收清单</div>
- [ ] `curl /health` 返回 `agent-memory-hub`
- [ ] `mem status` 的 `ready` 为 `ready`
- [ ] `mem doctor` 没有 `error`
- [ ] `mem db status` 的 `store` 为 `neo4j`，`in_sync` 为 `true`
- [ ] `mem selftest` 五项全部为 `true`
- [ ] 控制台能打开，概览页有数据
- [ ] `mem remember` 写入后，`mem recall` 能召回
- [ ] 至少一个 Agent 完成了“说一次 → 新会话答出”的闭环
</div>

### 2.6 安装阶段常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| `python3.12: command not found` | 没装 3.12，或只有系统自带的 3.9 | 安装 Python 3.12，用绝对路径运行 bootstrap |
| `error: externally-managed-environment` | 用系统 Python 直接 pip install | 不要绕过；bootstrap 会创建自己的 venv，用它 |
| `Permission denied` 写 `~/.agent-memory` | 目录属于 root，或磁盘权限异常 | `ls -ld ~/.agent-memory`；修正属主，不要用 sudo 运行 mem |
| bootstrap 卡在 pip 下载 | 网络或镜像问题 | 配置 pip 镜像，或让 Agent 重试并保留日志 |
| `Port 8787 is already used` | 另一个程序占用了端口 | `lsof -nP -iTCP:8787 -sTCP:LISTEN`；停掉占用者，或换端口（见 11.2） |
| Neo4j 安装失败 | 下载超时、Java 不兼容、Docker 未启动 | 先不管，Alma 会用内置索引；稍后 `mem db install` 重试 |
| 控制台打不开 | 服务没启动，或端口不是 8787 | `mem start`；`mem service status`；看 `~/.agent-memory/logs/hub.log` |

### 2.7 升级与卸载

升级不会动你的记忆数据：

```bash
cd ~/src/alma-memory-system
git pull
~/.agent-memory/.venv/bin/pip install -e .
mem stop && mem start
mem doctor
```

只移除 Agent 钩子、保留全部记忆：

```bash
mem uninstall --yes
```

彻底删除请先备份，再删除整个 `~/.agent-memory`。这一步不可逆，务必确认备份可用。

<h2 id="ch-3">3 控制台导览：13 张图看懂每个页面</h2>

控制台地址是 <http://127.0.0.1:8787/admin>，也可以运行 `mem ui`。它只接受本机请求。下面每张图里的金色圆圈编号，对应图下方的说明。

### 3.1 概览：先确认“是否正常”

<figure class="shot" id="fig-3-1">
<img src="docs/images/manual/screenshots/01-overview.jpg" alt="控制台概览页">
<figcaption><b>图 3-1</b> 概览页：统计卡、存储与同步、模型与任务。</figcaption>
</figure>

1. **“仅此设备”标记**：表示当前页面由本机 Hub 提供，数据没有经过云端控制台。
2. **四张统计卡**：记忆总数、已接入 Agent、待办任务、模型状态。数字异常时，先点右上角“刷新状态”。
3. **存储与同步**：Neo4j 里的实体和向量数量、是否已追上 Git、当前 Git HEAD、仓库位置、设备标识、上次整理时间。这里最重要的两个词是“已追上”和“落后”。
4. **模型与任务**：模型是否就绪、提取任务排队/运行/失败数量、模型调用次数和 Token、记忆投递次数。

<div class="callout tip" markdown="1">
<div class="callout-title">概览页只回答一个问题</div>
“现在能不能正常工作？”如果“存储与同步”显示“落后”，或者“模型与任务”里有失败，再往下看第 11 章；否则不需要每天盯着。
</div>

### 3.2 记忆列表：搜索与结果

<figure class="shot" id="fig-3-2">
<img src="docs/images/manual/screenshots/02-memories-list.jpg" alt="记忆搜索结果">
<figcaption><b>图 3-2</b> 记忆页：搜索框、空间过滤、结果卡片。</figcaption>
</figure>

1. **搜索区**：输入关键词；“空间”可以限定 `user/shared` 或某个 `project/...`；“包含已弃用和已取代”默认勾选，排查旧记忆时很有用。
2. **结果计数**：告诉你这次搜索命中几条。
3. **结果卡片**：内容、类型、版本、所属空间、更新时间、当前状态。
4. **“查看依据与版本”**：展开详情，这是判断一条记忆可不可信的地方。

### 3.3 记忆详情：证据、版本与修正

<figure class="shot tall" id="fig-3-3">
<img src="docs/images/manual/screenshots/03-memory-detail.jpg" alt="记忆详情页">
<figcaption><b>图 3-3</b> 记忆详情：内容、状态、元数据、支持依据、原始对话、历史版本、修正与弃用。</figcaption>
</figure>

1. **记忆内容**：当前生效的文本。
2. **状态与置信度**：有效、存疑、待复核等；置信度是模型的判断，不是法律事实。
3. **元数据表**：空间、来源 Agent、来源类型（explicit / observed / inferred）、归属（用户事实 / 用户指令 / Agent 操作）、层级、版本、适用条件、关键词、涉及实体、创建与更新时间。
4. **支持依据**：逐字引用。点开可以看到它来自哪一段原始对话；再往下是历史版本、修正输入框和“弃用这条记忆”。

<div class="callout warn" markdown="1">
<div class="callout-title">修正不是覆盖</div>
在“修正这条记忆”里保存后，会生成一个新版本，旧版本仍然在历史里。误操作可以用 `mem undo <记忆ID>` 撤回。弃用同理，不会物理删除。
</div>

### 3.4 活动：对话、提取、召回

活动页回答三个不同的问题：**谁上传了什么、从中提取了什么、给谁召回了什么**。

<figure class="shot" id="fig-3-4">
<img src="docs/images/manual/screenshots/04-activity-conversations.jpg" alt="活动页对话视图">
<figcaption><b>图 3-4</b> 对话视图：按 Agent 筛选，查看最近上传与最近召回时间。</figcaption>
</figure>

1. **三个视图**：对话、提取、召回。
2. **Agent 筛选**：只看某一个 Agent 的对话。
3. **最近活动条**：每个 Agent 的“最近上传 / 最近召回”。如果只有召回、没有上传，说明捕获钩子可能失效。
4. **对话卡片**：这一轮的摘要、来自哪个 Agent 和项目、是否已理解；展开可以看到完整原文和提取出的记忆。

<figure class="shot" id="fig-3-5">
<img src="docs/images/manual/screenshots/05-activity-extractions.jpg" alt="活动页提取视图">
<figcaption><b>图 3-5</b> 提取视图：每次认知提交新增、确认、更新、取代或弃用了什么。</figcaption>
</figure>

1. **“提取”页签**：展示每一次“认知提交”。
2. **一次认知提交**：例如一条“修订”，说明某条记忆被修正；右侧的“弃用 1”表示这次操作级联弃用了 1 条派生记忆。
3. **具体变化**：每条记忆显示状态、类型、内容和来源对话。这里能看出模型是“新增”还是“确认/更新”。

<figure class="shot" id="fig-3-6">
<img src="docs/images/manual/screenshots/06-activity-recalls.jpg" alt="活动页召回视图">
<figcaption><b>图 3-6</b> 召回视图：每一轮问了什么、命中几条、走的是哪几条检索通路。</figcaption>
</figure>

1. **“召回”页签**：查看每一轮注入。
2. **问题与命中数**：这一轮用户问了什么，注入了几条记忆。
3. **检索通路与命中内容**：`fulltext+vector+graph` 表示三路都参与了；下面列出实际注入的记忆。如果这里为空，Agent 那一轮就没有拿到记忆。

### 3.5 图谱：三种视角看同一份记忆

<figure class="shot graph" id="fig-3-7">
<img src="docs/images/manual/screenshots/07-graph-layered.jpg" alt="记忆图谱分层视图">
<figcaption><b>图 3-7</b> 分层视图：Agent → 原始对话 → 经历 → 记忆与实体，光点沿提取方向流动。</figcaption>
</figure>

1. **图谱摘要与“包含已弃用”**：当前图里有多少 Agent、对话、经历、记忆、实体和关系。排查历史问题时可以勾选包含已弃用。
2. **控制条**：辉光强度、分层 / 时间线 / 实体关系三种视角、“按时间回放”、“重置视角”。点击任意节点会高亮它的完整来龙去脉。

<figure class="shot graph" id="fig-3-8">
<img src="docs/images/manual/screenshots/08-graph-entities.jpg" alt="记忆图谱实体关系视图">
<figcaption><b>图 3-8</b> 实体关系视图：人、项目、模块、工具之间的关系网，连线上写着关系。</figcaption>
</figure>

实体关系视图适合回答“这个东西和什么有关”。例如支付项目里，`Aurora Shop` 连着 `Northpay`、`Stripe`、`pnpm` 和李娜；关系线上会写“负责”“使用”“确定”等。它展示的是**关系及其有效性**，不是单纯的共现。

<div class="callout tip" markdown="1">
<div class="callout-title">图看不了怎么办</div>
图谱依赖 WebGL。远程桌面、虚拟机或禁用硬件加速的浏览器可能显示空白。先换本机 Chrome / Safari 打开；仍然空白时，用 `mem doctor` 确认数据正常，再考虑浏览器设置。图谱空白不代表记忆丢失。
</div>

### 3.6 任务与同步

<figure class="shot tall" id="fig-3-9">
<img src="docs/images/manual/screenshots/09-jobs-sync.jpg" alt="任务与同步页">
<figcaption><b>图 3-9</b> 任务与同步：处理积压、立即同步、从 Git 重建索引、查看任务错误。</figcaption>
</figure>

1. **“处理最多 20 个待办”**：立刻跑一批提取任务，适合刚配好模型、积压较多时。
2. **“立即同步”**：拉取远端并推送本地。同步冲突时会停下来，不会强推。
3. **“重建索引”**：从 Git 重建 Neo4j，不改写记忆文件。索引损坏或升级后使用。
4. **同步状态**：已同步 / 领先 / 落后，以及当前索引代号和仓库位置。
5. **最近任务**：每条提取任务的 ID、状态、尝试次数、更新时间和错误详情。失败任务先看“错误与详情”，再决定重试还是修配置。

### 3.7 接入：给自研 Agent 发凭据

<figure class="shot" id="fig-3-10">
<img src="docs/images/manual/screenshots/10-access.jpg" alt="接入页">
<figcaption><b>图 3-10</b> 接入页：注册自研 Agent，查看已接入列表。</figcaption>
</figure>

1. **注册表单**：只用于你自己开发的 Agent；Claude Code、Codex、Cursor、OpenClaw、DSH 应该在终端用 `mem connect` 接入。
2. **名称**：会变成 `名称@设备名`，例如 `pixel-bot@studio-mac`。
3. **类型**：自研 Agent 保持 `generic`。
4. **已接入列表**：显示类型、设备、接入时间和是否有效；**不会显示令牌**。令牌保存在本机 `agents/<名称>.json` 凭据文件里，需要重建配置时重新运行 `mem connect`。

### 3.8 设置：四类外部连接

<figure class="shot tall" id="fig-3-11">
<img src="docs/images/manual/screenshots/11-settings-models.jpg" alt="设置页模型配置">
<figcaption><b>图 3-11</b> 模型与向量配置：预设、密钥、用途分别指定。</figcaption>
</figure>

1. **快速配置**：选服务商，填 API Key，保存并测试。带“含向量”的预设会同时配好向量模型。
2. **服务商下拉**：火山引擎方舟、DeepSeek、通义千问、OpenAI、Ollama 等。
3. **API Key 输入框**：显示“已保存可留空”时，留空表示保留原密钥，不会把密钥回显到页面。
4. **配置状态条**：告诉你怎么理解当前的模型状态。
5. **用途行**：提取、整理、向量可以分别指定提供方和模型。没有特殊需求时保持同一套即可。

<figure class="shot tall" id="fig-3-12">
<img src="docs/images/manual/screenshots/12-settings-connections.jpg" alt="设置页 Git 与 Neo4j">
<figcaption><b>图 3-12</b> GitHub 仓库与 Neo4j 连接。</figcaption>
</figure>

1. **GitHub 记忆仓库卡片**：当前仓库、同步状态、上次拉取/推送时间。建议使用空的私有仓库。
2. **仓库地址**：填 SSH 或 HTTPS 地址；“保存并测试”只验证连通性，不会立刻覆盖远端；“立即同步”才会拉取和推送。
3. **Neo4j 卡片**：运行状态、地址、实体/向量数量、是否追上 Git。可以在“已有实例”和“本机托管”之间切换。
4. **连接已有 Neo4j**：填 `bolt://127.0.0.1:7687` 这类地址、用户名、密码和数据库名。切换后会从 Git 自动重建，不影响档案。

### 3.9 维护：备份与诊断

<figure class="shot tall" id="fig-3-13">
<img src="docs/images/manual/screenshots/13-maintenance-doctor.jpg" alt="维护页">
<figcaption><b>图 3-13</b> 维护页：创建备份、运行 Doctor、查看检查结果。</figcaption>
</figure>

1. **创建备份卡片**：备份包含完整 Git 历史、未推送提交和待办任务，不包含模型密钥或 Agent 令牌。
2. **目标目录**：必须是这台机器上的路径，目录必须不存在或为空，且不能位于记忆仓库内部。
3. **“运行 Doctor”**：只读检查，不会修改文件或连接远端。
4. **检查结果**：仓库、工作区、未推送提交、运行时任务逐项给出状态和建议。Doctor 的检查说明目前是英文，这是产品现状。

<h2 id="ch-4">4 日常使用：查看、纠正、弃用、撤销</h2>

### 4.1 你不需要“维护记忆”

Alma 的设计目标是：正常工作时你什么都不用做。你唯一需要养成的习惯是——**当 Agent 说错了一件你确信它记住过的事，去控制台看一眼，而不是重新解释一遍**。

### 4.2 看它记住了什么

三种方式：

```bash
mem recall "支付方案"                 # 看召回结果，和 Agent 拿到的一样
mem recall "支付方案" --json          # 看结构化结果，含来源和分数
mem show <记忆ID>                     # 看一条记忆的全部细节
```

或者在控制台“记忆”页搜索。搜索是全文 + 向量 + 实体三路，换一种说法也能找到；找不到时，先取消空间限制，再勾选“包含已弃用和已取代”。

### 4.3 明确让它记住

有些内容你希望立刻写入，而不是等模型从对话里推断：

```bash
mem remember "回复一律使用简体中文" --scope user
mem remember "这个项目用 pnpm，禁止 npm" --scope project
mem remember "周三之前不要动生产数据库" --scope project --type todo
```

- `--scope user`：个人空间，所有项目可见。适合沟通习惯、通用偏好。
- `--scope project`：只在当前文件夹对应的项目里可见。适合技术选型、项目约定。
- `--type`：`fact`、`decision`、`convention`、`preference`、`experience`、`todo` 等。不确定就用默认的 `fact`。

`mem remember` 写入的是本地用户身份 `user@设备名`，不会冒充某个 Agent。

### 4.4 纠正一条记忆

控制台：记忆 → 搜索 → “查看依据与版本” → 在“修正后的内容”里改写 → “确认修正”。

命令行：

```bash
mem correct <记忆ID> "支付对账由王磊负责，不是李娜"
```

修正会生成新版本，旧版本保留。下一次召回使用的是新版本，历史仍可追溯。

<div class="callout tip" markdown="1">
<div class="callout-title">纠正时写“完整的新事实”</div>
不要写“不是李娜”这种只表达差异的句子。模型和人都需要一条能独立成立的记忆。写成“支付对账由王磊负责”，并保留必要的条件。
</div>

### 4.5 弃用与撤销

```bash
mem forget <记忆ID> --reason "这条已经过时"
mem undo <记忆ID>
```

弃用会沿来源链传播：如果一条记忆完全依赖被弃用的来源，它会被弃用；只失去部分来源的，会进入“待复核”。弃用不会删除文件，Git 历史里仍能查到。

如果你要弃用的是一整段原始对话（例如误捕获了敏感内容），用事件 ID：

```bash
mem forget-event <事件ID> --reason "误捕获"
```

事件 ID 可以在控制台的记忆详情或活动页看到，形如 `evt_...`。这会弃用该段对话以及**只由它得出**的记忆。

### 4.6 处理重复和矛盾

- **重复**：通常不需要手动合并。每晚整理会合并语义重复的记忆；急着处理时，保留更准确的一条，弃用另一条。
- **矛盾**：先确认哪条有时间或条件上的优势，修正正确的一条并弃用错误的一条。不要两条都留着让模型猜。
- **Agent 把自己的操作记成你的偏好**：在详情里看“归属”。如果是 `agent_action` 却被当成 `user_fact`，直接修正或弃用。

### 4.7 项目之间串味了

先确认两条记忆的“空间”：

- `user/shared` 本来就应该跨项目可见。如果不想跨项目，把它改成项目记忆。
- 两个项目共用了一个 Git 远端，或者都在同一个没有 `.agent-memory.json` 的父目录下，可能被识别成同一个项目。
- 需要强制区分时，在项目根目录放 `.agent-memory.json`：

```json
{"project": "my-shop", "project_id": "proj_my_shop"}
```

改完后新对话立即生效；已有记忆不会自动搬家，需要时手动修正空间或重新写入。

### 4.8 什么时候该找 Agent

| 你想做的事 | 自己做 | 交给 Agent |
|---|---|---|
| 改一条记忆的文字 | 控制台或 `mem correct` | 可以，但要给出记忆 ID |
| 判断为什么没召回 | 看活动页召回记录 | 适合，让 Agent 查日志和 doctor |
| 批量清理几十条过时记忆 | 不建议手工 | 适合，但必须逐条确认，不能批量删除 |
| 修 Neo4j / 模型 / 同步 | 按第 11 章 | 适合，让 Agent 先诊断再动手 |
| 迁移到新电脑 | 按第 8 章 | 适合，让 Agent 执行并验证 |

<h2 id="ch-5">5 多个 Agent 共用一份记忆</h2>

### 5.1 支持矩阵

| Agent | 每轮召回 | 每轮捕获 | 接入方式 | 特别注意 |
|---|---|---|---|---|
| Claude Code | 是 | 是 | `mem connect claude` | 改 `~/.claude/settings.json`，需重启 |
| Codex | 是 | 是 | `mem connect codex` | 首次要在 Codex 里执行 `/hooks` 信任 |
| Cursor | 是（首次工具调用时送达） | 是 | `mem connect cursor` | Cursor 不允许发送前注入 |
| OpenClaw | 是 | 是 | `mem connect openclaw` | 插件方式，需重启网关 |
| DeepSeek Harness | 是 | 是（实验性） | `mem connect dsh` | 需要按提示在 profile 里加两行 |
| 自研 Agent | 自行实现 | 自行实现 | `mem connect generic --name ...` | 见第 10 章；没有 transcript 文件时直接提交文本 |

### 5.2 接入一个 Agent

```bash
mem connect claude
mem connect codex
mem connect cursor
mem connect openclaw
mem connect dsh
```

可以加 `--name` 区分同一类 Agent 的多个实例，例如 `mem connect claude --name claude-work`。默认名称是 `claude-code`、`codex`、`cursor` 等。

接入时 Alma 会：

1. 在 `~/.agent-memory/agents/` 下创建身份和令牌（不会写进记忆仓库）。
2. 修改对应 Agent 的配置文件，并在 `~/.agent-memory/config-backups/<时间戳>/` 留备份。
3. 写入四个事件：会话开始、每轮开始前召回、工具调用后补送、每轮结束后捕获。

### 5.3 各 Agent 的验证方法

**Claude Code**

1. 完全退出并重新打开 Claude Code。
2. 新会话里说一件具体的事：“记住：部署脚本在 `scripts/deploy.sh`，不要直接跑 `make deploy`。”
3. 再开一个新会话问：“部署脚本在哪？”
4. 控制台“活动 → 对话”应出现 `claude-code@设备名` 的两轮记录；第二轮“召回”应包含那条记忆。

**Codex**

1. 重新打开 Codex。
2. 在会话里执行 `/hooks`，确认信任 Alma 写入的钩子。不信任就不会生效。
3. 按上面的方法做“说一次 → 新会话问一次”。
4. 如果完全没有记录，先看 `~/.codex/hooks.json` 是否存在，以及 `mem doctor` 是否提示该 Agent 没有活动。

**Cursor**

1. 重启 Cursor。
2. 提一个需要读文件或跑命令的问题，让 Agent 至少调用一次工具——记忆在这一刻送达。
3. 控制台应看到 `cursor@设备名` 的召回和捕获。

**OpenClaw**

1. `mem connect openclaw` 会复制插件到 `~/.agent-memory/plugins/openclaw`，并尝试执行 `openclaw plugins install --link ...`。
2. 如果提示“没有找到 openclaw 命令”，按提示手动安装并启用插件。
3. 重启 OpenClaw 网关。

**DeepSeek Harness**

`mem connect dsh` 会打印两行配置，需要放进 dsh profile 的 `cordis.patch.yml`。它是实验性接入，升级 dsh 后要重新确认。

### 5.4 多 Agent 同时工作时的规则

- **共享的是记忆，不是对话**。Claude Code 的原始对话不会直接出现在 Codex 的上下文里，除非它被提取成记忆。
- **项目空间优先**。两个 Agent 在同一个项目文件夹里工作，才共享项目记忆；在同一个 `user/shared` 里的偏好对所有项目可见。
- **同一会话内不重复注入**。默认 24 小时内同一条记忆不会反复塞给同一个会话。
- **写入会互相影响**。Codex 修正了一条记忆，Claude Code 下一轮就会拿到新版本。这是特性，不是冲突。
- **设备不同则来源不同**。同一条记忆在两台电脑上修改，会通过 Git 同步；冲突处理见第 8 章。

### 5.5 典型场景：设计、实现、 review 分工

1. 在 Claude Code 里定接口：“支付回调统一走 `/v1/payments/callback`，必须验签。”
2. 这条决定进入项目记忆。
3. 在 Codex 里实现退款接口，它会在开始前拿到这条决定，不需要你再解释。
4. Codex 发现签名库版本不兼容，把“使用 `northpay-signature@2`，1.x 不支持 SHA-256”写成经验。
5. Cursor 改前端时，也会拿到这两条，不会把旧版签名库接回来。

<div class="callout tip" markdown="1">
<div class="callout-title">让共享真正发生</div>
确保几个 Agent 打开的是**同一个项目文件夹**（或同一个 Git 仓库），并且都在同一台设备上，或者通过同一个 GitHub 记忆仓库同步。只在同一台电脑上安装多个 Agent，并不会自动让它们共享不同文件夹里的项目记忆。
</div>

<h2 id="ch-6">6 项目识别与隐私</h2>

### 6.1 项目是怎么认出来的

Alma 用 Agent 当前所在的文件夹来判断项目，按顺序匹配，第一条生效：

1. 当前或上级目录里的 `.agent-memory.json`。
2. 否则看 Git 仓库：有远端地址时，**同一个远端**在不同电脑上算同一个项目；没有远端时，用本机路径。
3. 否则就是这个文件夹本身；子文件夹会归入已知的上级项目。

用户主目录和文件系统根目录不会被当成项目。项目记忆只在该项目空间内召回，不会跨项目泄露。

### 6.2 用标记文件固定项目

在项目根目录创建 `.agent-memory.json`：

```json
{
  "project": "aurora-shop",
  "project_id": "proj_aurora_shop"
}
```

- `project` 是显示名；`project_id` 可以省略，省略时按名字生成稳定 ID。
- 想合并两台电脑上的普通文件夹，用 `mem projects attach <项目ID> <文件夹>`。
- 查看当前识别到的项目：`mem projects`。

<div class="callout warn" markdown="1">
<div class="callout-title">标记文件也会影响隐私</div>
同一个文件里的 `privacy` 字段优先级很高，而且**写错会按最严格处理**。见 6.3。
</div>

### 6.3 隐私：off 与 local

在任意文件夹放 `.agent-memory.json`，加上 `privacy`：

```json
{"privacy": "off"}
```

| 取值 | 捕获 | 召回 | 远端模型 | 适用场景 |
|---|---|---|---|---|
| 不写 / `normal` | 正常 | 正常 | 可以 | 默认 |
| `"off"` | 完全不捕获 | 仍然工作，默认只用本机 embedding | 不涉及 | 客户资料、公司内网、临时敏感目录 |
| `"local"` | 捕获，但只留在本机 | 正常，默认只用本机 embedding | 禁止，只能本机模型 | 个人日记、尚未公开的项目 |

`local` / `off` 目录默认 `"embedding": "local"`：没有配置本机 embedding 时，召回会跳过向量路，仍用全文、实体、时间和经历匹配，不会把提问或记忆正文发给远程向量服务。需要完整语义召回、并且接受内容离开本机时，可以显式写：

```json
{"privacy": "local", "embedding": "remote"}
```

`"embedding": "skip"` 则完全关闭该目录的向量召回。

显式 `mem remember` 不受捕获开关限制：在 `local` / `off` 目录里仍然会写入，但默认写进本机 `private_memories/`，不推送；加 `--share` 才写入可同步的记忆仓库。私有记忆在本机照常可搜，只是不会跨设备同步。

`privacy` 标记放在用户主目录，会对下面所有文件夹生效；放在项目根目录，只影响该项目。**第一条匹配的标记生效**，不会继续往上找。

<div class="callout danger" markdown="1">
<div class="callout-title">隐私标记失败时会“关门”</div>
如果 `.agent-memory.json` 不是合法 JSON，或者 `privacy` 写了未知值（例如 `"false"`、`"no"`、`"private"`），Alma 会按 `off` 处理：不捕获。这是有意的安全设计。发现“这个目录怎么什么都不记”时，先检查标记文件是否写错。
</div>

### 6.4 local 模式需要本机模型

`"local"` 的含义是：对话不推送、不发给远程模型。因此抽取和整理必须由本机模型完成；召回提问和记忆补向量也只使用本机 embedding，没有本机 embedding 时跳过向量路。使用 Ollama 时没问题；如果当前配置的是云端模型，Alma 不会把内容发出去，但也就不会产生新记忆。想让 local 目录也有记忆，运行：

```bash
mem model use ollama
mem model test extract
```

或者接受“只保存原文、不提取”，等以后切换本机模型再补处理。

`mem doctor`（或控制台的 Doctor）会检查本机已知的项目目录：如果某个 `local`/`off` 目录只配置了远程 embedding，会提示该目录的语义召回已降级，并给出放行或改本机 embedding 的办法。

### 6.5 隐私检查清单

- [ ] 客户资料、合同、身份证件目录设置了 `"off"`。
- [ ] 尚未公开的项目目录设置了 `"local"`。
- [ ] `.agent-memory.json` 是合法 JSON（可用 `python3 -m json.tool` 检查）。
- [ ] 没有把 API Key、Token、密码写进会被捕获的对话。
- [ ] 记忆仓库是私有仓库。
- [ ] 共享屏幕或录屏时，没有打开包含敏感记忆的控制台页面。

<h2 id="ch-7">7 模型与向量：配置、测试、更换</h2>

### 7.1 Alma 用模型做什么

| 用途 | 什么时候调用 | 不用会怎样 |
|---|---|---|
| 提取（extract） | 每轮对话后，判断该记什么、如何与旧记忆合并 | 只保存原文，不产生新记忆 |
| 整理（consolidate） | 每晚合并、提炼、标记矛盾 | 记忆会变多、变碎，但基本可用 |
| 向量（embedding） | 召回时做语义匹配，也用于给记忆建索引 | 只能全文和实体召回，换种说法就找不到 |

三者可以分开配置。预算有限时，至少配好提取；向量能显著改善跨语言和同义表达。

### 7.2 预设一览

| 预设 | 模型 | 向量 | 需要 Key | 备注 |
|---|---|---|---|---|
| `ark` | `deepseek-v4-1-flash` | `doubao-embedding-vision` | 是 | 一个 Key 全配好，中文推荐 |
| `deepseek` | `deepseek-chat` | 无 | 是 | 便宜，需另配向量 |
| `qwen` | `qwen-plus` | `text-embedding-v4` | 是 | 国内访问稳定 |
| `openai` | `gpt-4o-mini` | `text-embedding-3-small` | 是 | 需要能访问 OpenAI |
| `ollama` | `qwen2.5:7b` | 无 | 否 | 完全本机，质量取决于机器 |
| `claude-cli` | 借用 Claude Code | 无 | 否 | 消耗订阅额度 |
| `codex-cli` | 借用 Codex | 无 | 否 | 消耗订阅额度 |

```bash
mem model presets
mem model status
mem model use ark --key <你的Key>
mem model test extract
mem model test embedding
```

`mem model use ark` 会同时设置提取模型和向量模型。`mem model test embedding` 会真正调用一次向量接口，返回模型名和维度。

### 7.3 自定义 OpenAI 兼容服务

```bash
mem model set --url https://api.example.com/v1 --model my-model --key <Key> --name my-provider
mem model embedding my-provider my-embedding-model
mem model test extract
```

服务需要兼容 `/chat/completions`；向量服务需要兼容 `/embeddings`。本地 vLLM、LM Studio、Ollama 都可以这样接。

### 7.4 安全地更换模型

更换抽取模型通常没有副作用；**更换向量模型会让已有向量失效**，因为不同模型的向量空间不可比。

推荐顺序：

```bash
mem backup ~/Backups/alma-before-model-change
mem model use <新预设> --key <Key>
mem model test extract
mem model test embedding
mem rebuild --vectors
```

`mem rebuild --vectors` 会清空当前向量，让后台按新模型重新计算。已经缓存过的文本不会重复调用模型；没缓存的部分会产生调用费用。记忆本身不受影响。

<div class="callout tip" markdown="1">
<div class="callout-title">不想花钱重建向量</div>
可以先只换抽取模型，保留原向量模型。在控制台“设置 → 模型用途”里，把“提取”和“向量”分别指向不同提供方。等预算合适时再换向量。
</div>

### 7.5 预算控制

```bash
mem config set model_budget.daily_calls 200
mem config set model_budget.daily_tokens 300000
mem config set model_budget.daily_calls 0     # 0 表示当天不允许调用
```

达到上限后，新的提取任务会失败并记录原因，第二天自动恢复。`mem config show` 可以看到当前预算和所有设置。

### 7.6 模型故障对照

| 报错/现象 | 含义 | 处理 |
|---|---|---|
| `HTTP 401` | Key 无效或过期 | 重新 `mem model use ... --key`，再测试 |
| `HTTP 403` | Key 没有该模型权限，或地区限制 | 在服务商控制台开通模型 / 换区域 |
| `HTTP 404` | 模型名或 Base URL 不对 | 核对预设；自定义服务检查 `/v1` 后缀 |
| `HTTP 429` | 限流或额度用尽 | 降低并发/预算，或换模型 |
| `request failed (TimeoutError)` | 网络或服务超时 | 检查网络；稍后 `mem model test` |
| `model returned invalid JSON` | 模型没有按格式输出 | 换更强的模型；或 `mem process` 重试 |
| `command 'claude' was not found on PATH` | 借用 CLI 但命令不可用 | 安装 CLI，或改用 API Key |
| `daily model call budget exceeded` | 触发每日预算 | 调高预算或等第二天 |
| `no model configured for 'extract'` | 还没配提取模型 | `mem setup` 或 `mem model use` |

日志里不会记录完整提示词和密钥；排查时看任务详情里的错误类型即可。

<h2 id="ch-8">8 Git 仓库、多设备与同步</h2>

### 8.1 记忆仓库里有什么

```text
events/<agent@device>/<session>/   原始对话，从不改写
memories/                          当前记忆
revisions/<memory-id>/             每条记忆的每个版本
entities/                          人、项目、模块、工具
episodes/                          经历：目标、步骤、结果
relations/                         实体关系与有效期
commits/                           认知提交记录
deprecations/                      弃用记录
projects/  agents/                 项目与 Agent 身份（不含令牌）
```

它是普通 Git 仓库，可以直接 `git log`、`git diff`。每次变化都是一次提交，作者是 `agent@device` 或 `user@device`，所以能回答“谁在什么时候学到了什么”。

### 8.2 创建并连接私有仓库

1. 在 GitHub 新建一个**空**的私有仓库，不要勾选 README、.gitignore、license。
2. 配置 SSH（推荐）：

```bash
ssh-keygen -t ed25519 -C "alma@你的设备名"   # 如果还没有 Key
cat ~/.ssh/id_ed25519.pub                     # 添加到 GitHub → Settings → SSH keys
ssh -T git@github.com                         # 看到 successfully authenticated
```

3. 在 Alma 里设置远端并推送：

```bash
mem setup            # 第 4 步填仓库地址
# 或
mem config set ...   # 不适用；直接用控制台“设置 → GitHub 记忆仓库”
mem push
```

控制台的“保存并测试”只检查地址是否可达；“立即同步”才会真正拉取/推送。第一次推送后，刷新 GitHub 应该能看到 `events/`、`memories/` 等目录。

### 8.3 第二台电脑

1. 在新电脑上完成第 2 章的安装（bootstrap，不要急着 setup）。
2. 运行 `mem setup`，设备名换一个（例如 `laptop`），模型按需配置。
3. 第 4 步填入**同一个** GitHub 仓库地址。
4. 启动后 Hub 会拉取远端历史并重建本机 Neo4j。
5. 用 `mem status`、`mem db status` 确认 `in_sync` 为 `true`。

<div class="callout tip" markdown="1">
<div class="callout-title">同一仓库不等于同一项目</div>
项目的跨设备身份来自项目自己的 Git 远端或 `.agent-memory.json`。记忆仓库的远端只负责同步记忆，不决定项目归属。如果新电脑上的项目路径不同，用 `mem projects attach <项目ID> <文件夹>` 归入已有项目。
</div>

### 8.4 同步节奏

- 启动时拉取一次。
- 每 4 小时拉取一次（`mem config set sync.pull_hours`）。
- 每晚整理后推送（`mem config set consolidate.hour`）。
- 手动：`mem sync`、`mem pull`、`mem push`。

同步状态的含义：

| 状态 | 含义 | 需要做什么 |
|---|---|---|
| `not_configured` | 没设远端 | 只在本机使用，或去设置里填地址 |
| `synced` | 本地与远端一致 | 无 |
| `pending` | 有本地提交未推送，或远端有新提交 | `mem sync` |
| `offline` | 连不上远端 | 检查网络、SSH Key、仓库权限 |
| `conflict` | 同一文件在两边都被修改 | 不要强推；见 8.5 |

### 8.5 同步冲突

Alma 在拉取时用 rebase，冲突时会中止并保留本地修改，报错类似：

```text
Remote changes conflict with local memory; local changes were preserved.
```

正确处理顺序：

```bash
mem backup ~/Backups/alma-before-conflict
cd ~/.agent-memory/repository
git status
git log --oneline --left-right --graph HEAD...origin/main
```

然后让 Agent 帮你逐文件合并，原则是：**两边的原始对话都要保留，记忆冲突按时间和证据取舍，不删除任何 events**。

<div class="callout agent" markdown="1">
<div class="callout-title">交给 Agent · 处理同步冲突</div>
`~/.agent-memory/repository` 出现了 Git 同步冲突。请先备份到 `~/Backups/alma-conflict-<日期>`，再处理。约束：

1. 不要执行 `git push --force`，不要 `git reset --hard` 丢弃任何一方。
2. `events/` 下的原始对话必须全部保留；如果同一事件两边都有，保留内容更完整的一份，并在提交信息里说明。
3. `memories/` 和 `revisions/` 的冲突，按 `updated_at` 和证据判断；无法判断时两条都保留，把较旧的一条标为 `review`，不要直接删除。
4. 解决后运行 `mem rebuild`、`mem doctor`，确认 Neo4j 追上 Git。
5. 把处理的文件列表和判断依据发给我，等我确认后再 `mem push`。
</div>

### 8.6 仓库变大怎么办

原始对话会持续增长。Git 能处理，但 clone 会变慢。建议：

- 不要把大文件、模型权重、截图放进记忆仓库。
- 定期 `git gc`（在仓库目录内），不要在 Hub 运行时手动改写历史。
- 如果确实需要压缩历史，先备份，并接受“旧提交无法从已 clone 的副本删除”的事实。

<h2 id="ch-9">9 备份、恢复与灾难场景</h2>

### 9.1 备份

```bash
mem backup ~/Backups/alma-2026-11-06
```

要求：

- 目标目录必须不存在或为空。
- 不能位于记忆仓库内部。
- 备份包含 Git 工作区、完整历史、未推送提交、待办任务和配置（不含密钥）。
- 模型 Key、Agent 令牌、已完成的模型日志不会进入备份。

建议在以下时机备份：换模型/换向量、升级 Alma、处理同步冲突前、大规模清理记忆前、换电脑前。

### 9.2 从备份恢复

恢复到一个**新的空目录**，不要覆盖正在使用的 home：

```bash
mem restore ~/Backups/alma-2026-11-06 ~/.agent-memory-restored
```

然后把新目录作为 home 启动并验证：

```bash
mem --home ~/.agent-memory-restored status
mem --home ~/.agent-memory-restored doctor
```

确认无误后，再决定是否用它替换 `~/.agent-memory`。恢复不会重建远端地址和密钥，需要重新配置 GitHub 仓库和模型 Key。

### 9.3 灾难对照表

| 场景 | 数据是否丢失 | 处理 |
|---|---|---|
| Neo4j 崩溃 / 索引损坏 | 不丢，Git 有全量 | `mem db stop` → `mem db install`（或 `start`）→ `mem rebuild` → `mem stop && mem start` |
| 误删 `~/.agent-memory` | 本机丢失，远端有 | 重新 bootstrap + setup，填同一个 GitHub 仓库 |
| 笔记本丢失 | 远端有 | 新机器安装，setup 填同一仓库；立刻更换 GitHub 密码和模型 Key |
| 记忆仓库损坏但远端正常 | 不丢 | 把 `~/.agent-memory/repository` 改名保留，重新 clone / setup |
| 远端被误删 | 本机有 | 从本机 `mem push` 到新建仓库；或从备份恢复 |
| 误弃用一批记忆 | 不丢 | `mem undo <记忆ID>` 逐条撤销；或从 Git 历史恢复对应文件 |
| API Key 泄露 | 可能被滥用 | 立即在服务商后台吊销并换新 Key；检查记忆仓库历史是否包含密钥 |
| Agent 令牌泄露 | 可能被本机以外滥用 | 移除并重新接入该 Agent（见 12.4） |

### 9.4 恢复后的验收

- [ ] `mem doctor` 无 `error`
- [ ] `mem db status` 的 `in_sync` 为 `true`
- [ ] 控制台记忆数量和备份前接近
- [ ] 随机抽 3 条记忆，证据和原始对话都在
- [ ] 至少一个 Agent 能正常召回和捕获
- [ ] GitHub 仓库能正常拉取/推送

<h2 id="ch-10">10 接入你自己开发的 Agent</h2>

### 10.1 注册与凭据

```bash
mem connect generic --name my-agent
```

凭据写在 `~/.agent-memory/agents/my-agent.json`：

```json
{"agent_id": "my-agent@studio-mac", "token": "mem_...", "hub_url": "http://127.0.0.1:8787"}
```

令牌保存在本机 `agents/<名称>.json` 凭据文件里，控制台不会再次显示；需要重建配置时重新运行 `mem connect`。所有请求带 `Authorization: Bearer <token>`。不要把令牌写进代码仓库、日志或聊天记录。

### 10.2 每轮开始前：召回

```http
POST /v1/hook/recall
Authorization: Bearer <token>
Content-Type: application/json

{
  "session_id": "会话ID",
  "prompt": "用户这一轮的输入",
  "cwd": "/当前/工作目录"
}
```

返回：

```json
{"context": "<memory_context>…</memory_context>"}
```

把 `context` 原样放进这一轮上下文；为空时不要放。建议超时 1.5 秒，失败就什么都不注入，绝不阻塞对话。

如果你的 Agent 只能在第一次工具调用时注入，传 `"mode": "prepare"`，之后调用：

```http
POST /v1/hook/mid
{"session_id": "会话ID"}
```

取回准备好的上下文。

### 10.3 每轮结束后：提交

```http
POST /v1/turns
Authorization: Bearer <token>
Content-Type: application/json

{
  "session_id": "会话ID",
  "cwd": "/当前/工作目录",
  "turns": [{
    "native_turn_id": "这一轮在你系统里的唯一ID",
    "user_text": "用户原话",
    "assistant_text": "Agent 的最终回复",
    "tools": [{"name": "Bash", "summary": "pnpm test (exit 0)"}],
    "occurred_at": 1767225600
  }]
}
```

- `native_turn_id` 是幂等键，重复提交会被识别为重复，可以放心重试。
- `tools` 可选，但排障类对话里很有价值。
- `occurred_at` 是 Unix 秒；不传则用服务器时间。

**没有 transcript 文件的 Agent（例如 Trae）** 不需要写新的 parser：Stop hook 直接把这一轮文本提交给 `/v1/hook/capture` 即可。

```http
POST /v1/hook/capture
Authorization: Bearer <token>
Content-Type: application/json

{
  "session_id": "会话ID",
  "cwd": "/当前/工作目录",
  "text_content": "Agent 的最终回复",
  "last_assistant_message": "Agent 的最终回复",
  "native_turn_id": "可选的幂等ID"
}
```

也可以直接调用 `/v1/turns`。两者的区别只是入口：`/v1/hook/capture` 在有 `transcript_path` 时走文件解析，没有时把文本当作一轮对话。`text_content` 会作为回复文本保存；如果 Agent 还能提供用户原话，放进 `user_text` 字段。没有 `native_turn_id` 时 Hub 会用内容哈希生成一个，重复提交同一轮不会重复入库。

### 10.4 Hub 不可达时：离线暂存

把同样的 `turns` 请求写到 `~/.agent-memory/spool/<任意名>.json`：

```json
{"agent_id": "my-agent@studio-mac", "action": "turns", "body": {"session_id": "...", "cwd": "...", "turns": []}}
```

Hub 恢复后会自动补交。不要自己删除 spool 里的文件，除非确认已经处理过。

### 10.5 最小接入循环（伪代码）

```python
context = post("/v1/hook/recall", {
    "session_id": session_id, "prompt": user_text, "cwd": os.getcwd()
}, timeout=1.5).get("context", "")
messages = ([{"role": "system", "content": context}] if context else []) + history
reply = my_agent.run(messages)
post("/v1/turns", {
    "session_id": session_id, "cwd": os.getcwd(),
    "turns": [{"native_turn_id": turn_id, "user_text": user_text,
               "assistant_text": reply, "occurred_at": int(time.time())}]
})
```

### 10.6 接入自检

- [ ] `POST /v1/hook/recall` 返回 200，`context` 可能为空但不报错。
- [ ] `POST /v1/turns` 返回 accepted，控制台“对话”出现记录。
- [ ] 第二轮能召回上一轮写入的记忆。
- [ ] Hub 停止时请求失败，但你的 Agent 仍能正常回答。
- [ ] spool 文件在 Hub 恢复后被清空。
- [ ] 令牌没有出现在日志里。

<h2 id="ch-11">11 故障排查矩阵</h2>

### 11.1 五分钟定位法

按顺序做，不要一上来就重装：

```bash
mem status
mem doctor
curl -s http://127.0.0.1:8787/health
tail -n 80 ~/.agent-memory/logs/hub.log
tail -n 80 ~/.agent-memory/logs/hook.log
mem db status
```

- `mem status` 告诉你“有没有模型、有多少记忆、同步到哪”。
- `mem doctor` 给出可操作的检查项，直接读 `message` 和 `action`。
- `/health` 确认服务进程。
- `hub.log` 看后端异常，`hook.log` 看 Agent 侧调用失败。
- `mem db status` 看 Neo4j 是否追上 Git。

### 11.2 安装与启动

| 现象 | 先检查 | 处理 |
|---|---|---|
| 命令 `mem` 不存在 | PATH | `export PATH="$HOME/.agent-memory/.venv/bin:$PATH"` |
| `mem setup` 中途退出 | 终端输出 | 重跑 `mem setup`，已填值会保留；不要删除 home |
| 8787 被占用 | `lsof -nP -iTCP:8787 -sTCP:LISTEN` | 停掉占用进程；或 `mem start --port 8790` 换端口，并确保 Hook 使用新端口 |
| 服务启动即退出 | `~/.agent-memory/logs/hub.log` | 常见为依赖损坏、端口占用、home 权限；按日志修复后 `mem start` |
| 开机没有自启 | `mem service status` | `mem service install`；macOS 检查 `~/Library/LaunchAgents/com.agent-memory.hub.plist` |
| 升级后命令报 ImportError | venv 与代码不同步 | 在仓库目录重新 `pip install -e .`，再重启服务 |

### 11.3 捕获与召回

| 现象 | 先检查 | 处理 |
|---|---|---|
| Agent 完全没有记录 | 是否重启过 Agent | 重启；Codex 执行 `/hooks`；Cursor 先触发一次工具调用 |
| 只有召回，没有捕获 | `mem doctor` 是否提示“捕获钩子可能失效” | 看 `hook.log`；重新 `mem connect <agent>` |
| 有捕获，但召回为空 | 活动页召回记录、记忆空间 | 确认记忆在同一个项目空间；搜索是否真的存在 |
| 召回内容不相关 | 查询词、向量是否配置 | `mem model test embedding`；检查是否只有全文召回 |
| 对话被记成“未理解” | 模型配置、任务错误 | `mem model test extract`；`mem process` 重试 |
| 某目录完全不捕获 | `.agent-memory.json` | 检查 `privacy` 是否为 `off` 或写错（写错会按 off 处理） |
| 同一个会话重复注入 | `recall.dedup_hours` | 默认 24 小时；可调大，不建议关掉 |
| 子目录没有被识别为项目 | 项目规则 | 在项目根目录加 `.agent-memory.json`；`mem projects` 查看 |

### 11.4 模型与向量

| 现象 | 先检查 | 处理 |
|---|---|---|
| 所有任务失败，错误含 401/403 | Key、权限 | 重新配置 Key；确认模型已开通 |
| 404 | Base URL、模型名 | 核对预设；自定义服务注意 `/v1` |
| 429 | 额度/限流 | 降低预算或换模型；等待恢复 |
| 向量测试失败 | 该提供方是否支持 embeddings | 换带向量的预设，或单独指定向量模型 |
| 换向量模型后召回变差 | 向量是否重建 | `mem rebuild --vectors`，等待后台回填 |
| 预算报错 | `model_budget` | `mem config show` 查看，调高或等次日 |
| 借用 CLI 失败 | 命令是否存在、是否登录 | `which claude` / `which codex`；先在终端手动跑一次 |

### 11.5 Neo4j 与索引

| 现象 | 先检查 | 处理 |
|---|---|---|
| 概览显示“Neo4j 没有运行” | `mem db status` | `mem db install`（已装则 `mem db start`），再 `mem stop && mem start` |
| 显示“落后于 Git” | `graph_watermark` 与 `git_head` | `mem rebuild`；重启也会自动补齐 |
| 图谱空白但列表正常 | WebGL/浏览器 | 换本机浏览器；图谱空白不等于数据丢失 |
| 向量数为 0 | 是否配置向量模型 | 配置后 `mem rebuild --vectors` |
| `mem db connect` 后仍用旧库 | 服务是否重启/重载 | 控制台会热切换；命令行连接后按提示 `mem stop && mem start` |
| Neo4j 密码忘记 | 本机密钥存储 | 不要手改数据库；让本机托管实例重装，或重置已有实例密码后重新 connect |

### 11.6 同步与 Git

| 现象 | 先检查 | 处理 |
|---|---|---|
| `offline` | 网络、SSH、权限 | `ssh -T git@github.com`；`git -C ~/.agent-memory/repository remote -v` |
| `pending` 长期不消失 | 是否有本地提交 | `mem sync`；看 `git status` |
| `conflict` | 哪些文件冲突 | 按 8.5 处理，不强推 |
| 推送被拒绝（non-fast-forward） | 远端有新提交 | 先 `mem pull`，再 `mem push` |
| 仓库体积过大 | 历史中的大文件 | 不要删 events；用 `git gc`；必要时另建仓库迁移 |
| 新设备 join 后历史不对 | 是否用了同一仓库 | 确认仓库地址；`mem db status` 看是否追上 |

### 11.7 任务、整理与性能

| 现象 | 先检查 | 处理 |
|---|---|---|
| 待办任务一直增加 | 模型是否可用、预算 | 修模型；`mem process` 手动跑一批 |
| 任务失败但错误为空 | 看任务详情/`hub.log` | 常见为网络超时；重试；持续失败换模型 |
| 每晚整理没有发生 | 电脑是否开机、服务是否运行 | 整理在本地时间 `consolidate.hour`（默认 3 点）；关机时会错过 |
| 记忆越来越多、重复 | 整理是否运行 | `mem consolidate` 手动触发一次；检查模型是否可用 |
| 控制台很慢 | 记忆/图谱规模 | 缩小搜索范围；图谱分批加载；清理浏览器缓存 |
| 磁盘占用增长 | `du -sh ~/.agent-memory/*` | 主要是 Git 历史和 Neo4j；备份后 `git gc`，不要删 events |

### 11.8 权限与安全

| 现象 | 先检查 | 处理 |
|---|---|---|
| `Permission denied` 写 home | 目录属主 | `ls -ld ~/.agent-memory`；修正属主，不要 sudo 运行 |
| Hook 执行失败 | `hook.log` 中的路径/权限 | 确认 venv 路径存在；重新 `mem connect` |
| 控制台拒绝访问 | 是否本机、Host 头 | 只从本机 `127.0.0.1` 打开；远程管理需 admin token |
| 记忆里出现密钥 | 搜索仓库 | 立即吊销 Key；按 12.5 处理历史 |
| Agent 令牌失效 | 是否被移除/重装 | `mem connect <agent> --remove` 后重新接入 |

<h2 id="ch-12">12 隐私与安全</h2>

### 12.1 数据边界

- 记忆仓库、Neo4j、模型 Key、Agent 令牌都在本机。
- 控制台和管理 API 只监听 `127.0.0.1`，并校验 `Host` 头，网页无法通过 DNS 重绑定访问。
- 远程管理需要 `~/.agent-memory/admin-token` 中的令牌；默认不建议开启。
- Neo4j 只监听本机，密码随机生成并保存在本机密钥存储。
- 模型 Key 和 Agent 令牌不会进入记忆仓库。

### 12.2 脱敏

在写入记忆仓库、发给模型、写入召回日志之前，Alma 会识别并替换常见密钥格式：API Key、Bearer Token、私钥块等。它降低误泄露概率，但**不是保险箱**，不能保证识别所有敏感内容：

- 不要把密码、身份证号、银行卡号写进对话。
- 不要把 `.env` 内容整段贴给 Agent。
- 脱敏后的内容仍然可能包含业务敏感信息。

### 12.3 隐私模式

见第 6 章。再强调一次：`privacy` 写错会按 `off` 处理，这是有意的失败关闭设计。

### 12.4 令牌与密钥泄露的处置

1. **模型 Key 泄露**：立刻在服务商后台吊销，生成新 Key，`mem model use ... --key <新Key>`，再 `mem model test`。
2. **Agent 令牌泄露**：`mem connect <agent> --remove`，再 `mem connect <agent>` 重新生成；旧令牌立即失效。
3. **admin token 泄露**：运行 `mem admin-token rotate`。Hub 正在运行时会立即生成新令牌，旧令牌当场失效；Hub 未运行时会写入本机，下次启动生效。不要只删除 `~/.agent-memory/admin-token` 文件——它只是副本，重启后仍会读回旧令牌。
4. **GitHub 凭据泄露**：吊销 SSH Key / PAT，重新配置；检查仓库是否有异常提交。
5. **记忆仓库里出现密钥**：先吊销密钥，再评估历史。普通 Git 历史无法保证从已 clone/fork 的副本删除；最稳妥是新建仓库并只迁移干净内容。

### 12.5 Git 历史的边界

Alma 用 Git 保存完整历史，这是可追溯性的来源，也是隐私上的限制：

- 弃用一条记忆不会从历史中删除它。
- 删除文件并提交也不会从旧提交中删除。
- 已经 clone 或 fork 的副本不受你控制。

因此，**敏感内容不要进入记忆仓库**，而不是“事后删除”。使用 `off` / `local` 从源头阻止捕获，比任何清理都可靠。

### 12.6 安全检查清单

- [ ] 记忆仓库是私有仓库。
- [ ] `mem status` / 控制台没有暴露令牌。
- [ ] `~/.agent-memory` 权限为当前用户可读写（通常 700）。
- [ ] 不在共享屏幕上打开控制台敏感页面。
- [ ] 模型 Key 只存在本机，未写进脚本或仓库。
- [ ] 敏感目录设置了 `off` 或 `local`。
- [ ] 换电脑/丢设备后，已吊销旧 Key 和令牌。

<h2 id="ch-13">13 让 Agent 自动修复：6 个可复制提示词</h2>

### 13.1 使用原则

Agent 能大幅降低排障成本，但必须给它边界：

- **先诊断，后动手**。要求它先给出证据（命令输出、日志、`mem doctor` 结果），再提出方案。
- **不可逆操作先确认**。删除、`git push --force`、`git reset --hard`、改远端历史、吊销 Key，都必须先问你。
- **备份先行**。改模型、处理冲突、批量清理前，先 `mem backup`。
- **不把密钥发到聊天里**。让 Agent 从环境变量或本机配置文件读取，不要粘贴。
- **改完必须验证**。要求它跑 `mem doctor`、`mem selftest` 和相关业务验证。

| 操作 | 谁可以做 | 是否需要确认 |
|---|---|---|
| 读日志、`mem status/doctor/db status` | Agent | 不需要 |
| 重启服务、`mem rebuild` | Agent | 建议告知 |
| 改模型配置、换向量 | Agent | 需要确认（可能产生费用） |
| 修正/弃用单条记忆 | Agent | 需要确认记忆 ID |
| 批量弃用、删除文件、改 Git 历史 | 只有你 | 必须逐条确认 |
| `git push --force`、删除远端仓库 | 只有你 | 禁止委托 |

### 13.2 提示词一：安装与验收

<div class="callout agent" markdown="1">
<div class="callout-title">交给 Agent · 安装并给出验收报告</div>
请在这台电脑上安装 Alma，并按手册第 2 章完成验收。要求：

1. 先检查 Python 3.12、Git、磁盘和网络，把结果列出来。
2. clone `https://github.com/cxy2881699/alma-memory-system.git` 到 `~/src/alma-memory-system`。
3. 运行 `python3.12 install/bootstrap.py ~/.agent-memory`。
4. 运行 `mem setup --yes --device-name <设备名> --model none --no-start`，先不配置模型、不接 Agent。
5. 运行 `mem start`、`mem status`、`mem doctor`、`mem db status`、`mem selftest`，把完整输出发给我。
6. 告诉我：哪些通过、哪些失败、失败项的下一步命令是什么。

不要使用 sudo，不要删除已有 `~/.agent-memory`，不要连接任何远端仓库。
</div>

### 13.3 提示词二：Agent 不记事

<div class="callout agent" markdown="1">
<div class="callout-title">交给 Agent · 诊断“Agent 不记事”</div>
我的 <Agent 名称> 似乎没有使用 Alma 的记忆。请只做只读诊断，不要修改配置：

1. 运行 `mem status`、`mem doctor`、`mem db status`。
2. 查看 `~/.agent-memory/logs/hook.log` 最近 100 行，找 `recall`、`capture`、`spooled`、`error`。
3. 检查该 Agent 的配置文件是否存在且包含 Alma 的 Hook：Claude Code 看 `~/.claude/settings.json`，Codex 看 `~/.codex/hooks.json`，Cursor 看 `~/.cursor/hooks.json`。
4. 检查 `~/.agent-memory/config-backups/` 最近一次备份时间，确认接入时确实写过配置。
5. 给出结论：是“没接入”“接入了但没重启”“Codex 没信任 /hooks”“捕获失败”还是“召回为空”，并给出最小修复步骤。

不要重新运行 `mem setup`，不要覆盖配置文件。
</div>

### 13.4 提示词三：模型、Neo4j 或同步坏了

<div class="callout agent" markdown="1">
<div class="callout-title">交给 Agent · 修复基础设施</div>
Alma 出现了基础设施问题。请先诊断，再按下面的边界修复：

1. 依次运行 `mem status`、`mem doctor`、`mem db status`、`mem model status`，把输出发给我。
2. 如果是 Neo4j 没运行：先 `mem db start`；失败则 `mem db install`；成功后 `mem rebuild`，再 `mem stop && mem start`，最后重新 `mem doctor`。
3. 如果是模型 401/403/404：不要猜 Key，先告诉我具体错误，等我提供新 Key。
4. 如果是同步冲突：先 `mem backup ~/Backups/alma-$(date +%F-%H%M)`，然后只做 `git status` 和 `git log` 分析，不要合并、不要推送，把冲突文件列表发给我。
5. 每一步执行前说明命令和影响；不要 `git push --force`，不要删除 `~/.agent-memory`。
</div>

### 13.5 提示词四：迁移到新电脑

<div class="callout agent" markdown="1">
<div class="callout-title">交给 Agent · 迁移 Alma 到新电脑</div>
我要把这台电脑上的 Alma 迁移到新电脑。请：

1. 在这台电脑上运行 `mem backup ~/Backups/alma-migrate-$(date +%F)`，确认备份目录里有 `repository/`、`runtime/`、`manifest.json`。
2. 在新电脑上安装 Python 3.12、Git，clone 仓库并运行 bootstrap。
3. 在新电脑上运行 `mem setup`，设备名用 `<新设备名>`，模型配置与旧电脑一致，GitHub 仓库填同一个地址。
4. 启动后运行 `mem status`、`mem db status`、`mem doctor`，确认 `in_sync` 为 `true`。
5. 用 `mem recall "<一条旧记忆的关键词>"` 验证历史记忆可召回。
6. 把两台电脑的 `mem status` 摘要发给我对比。

约束：不要在两台电脑上同时向同一个仓库做大批量写入；迁移期间不要强推；密钥在新电脑上重新输入，不要通过聊天传输。
</div>

### 13.6 提示词五：清理错误记忆

<div class="callout agent" markdown="1">
<div class="callout-title">交给 Agent · 清理一批错误记忆</div>
我想清理一批错误或过时的记忆。请只做分析和提议，不要直接修改：

1. 用 `mem recall` 或控制台搜索找出相关记忆，列成表格：ID、内容、状态、空间、更新时间、证据摘要。
2. 对每条给出建议：保留、修正（给出完整新文本）、弃用（给出理由）、合并。
3. 标出哪些操作会级联影响派生记忆。
4. 等我逐条确认后，再执行 `mem correct` / `mem forget`。
5. 每执行 5 条，运行一次 `mem doctor`，并在最后给出变更清单。

禁止批量删除文件、禁止改写 Git 历史、禁止一次弃用超过我确认的范围。
</div>

### 13.7 提示词六：隐私与密钥审计

<div class="callout agent" markdown="1">
<div class="callout-title">交给 Agent · 隐私审计</div>
请对 Alma 做一次隐私审计，只读，不修改：

1. 找出所有 `.agent-memory.json`，列出路径、`project`、`privacy` 值；标出非法 JSON 和未知 privacy 值（它们会按 off 处理）。
2. 检查 `~/.agent-memory/repository` 是否配置了远端，远端是否为私有仓库（能判断多少写多少）。
3. 在仓库里搜索常见密钥模式（`sk-`、`ghp_`、`AKIA`、`BEGIN PRIVATE KEY`、`Bearer `），只报告文件名和行号，不要把匹配内容打印出来。
4. 检查 `~/.agent-memory` 的权限，以及 `admin-token` 是否存在。
5. 给出风险清单和处置建议，按“立即处理 / 计划处理 / 可接受”分级。
6. 不要修改任何文件，不要推送，不要吊销任何密钥。
</div>

<h2 id="ch-14">14 附录：FAQ、术语、命令与配置</h2>

### 14.1 常见问题

**Q1：Alma 会把我的对话发到云端吗？**
只有在配置了云端模型时，才会把“需要理解的这一轮对话”发给该模型服务；召回、存储、控制台都在本机。`privacy: "local"` 的目录不会发给远程模型。

**Q2：不用 GitHub 可以吗？**
可以。不配置远端就是纯本机模式；但换电脑或硬盘损坏时无法从远端恢复，必须依赖本地备份。

**Q3：必须装 Neo4j 吗？**
不是必须。没有 Neo4j 时用内置 SQLite 索引，只有全文检索；图关联和向量召回不可用。建议装，因为它是体验的核心。

**Q4：为什么 Agent 没有主动说“我记得”？**
Alma 把记忆放进上下文，不要求 Agent 声明。你可以直接问“根据你记得的……”，或看活动页确认召回是否发生。

**Q5：一条记忆多久会被遗忘？**
不会自动删除。过时的待办会过期，重复的会在每晚整理时合并，矛盾的会被标记。弃用是软删除，历史保留。

**Q6：可以手动编辑记忆文件吗？**
可以，但不推荐。手动改 JSON 容易破坏版本和证据链。优先用控制台或 `mem correct`；改完运行 `mem rebuild`。

**Q7：为什么同一件事被记成两条？**
可能来自两个项目空间、两个 Agent，或模型判断为不同实体。先看空间和证据；确实重复时保留更准确的一条，弃用另一条，或等每晚整理合并。

**Q8：换模型后旧记忆会消失吗？**
不会。记忆文本和 Git 档案不变；只有向量需要按新模型重建（`mem rebuild --vectors`）。

**Q9：可以同时用两个模型吗？**
可以。提取、整理、向量可以分别指定提供方和模型；在控制台“设置 → 模型用途”里配置。

**Q10：Agent 的对话原文在哪里？**
在 `~/.agent-memory/repository/events/<agent@device>/<session>/`，也可以在控制台活动页展开查看。

**Q11：如何彻底删除一条敏感记忆？**
先弃用，再评估 Git 历史。普通 Git 无法保证从已 clone 的副本删除；最稳妥是重建仓库并只迁移干净内容。不要把“弃用”当成“物理删除”。

**Q12：为什么 `mem doctor` 有 warning？**
warning 不一定是故障。例如“还没有配置模型”“Neo4j 落后于 Git”“某个 Agent 接入后还没有活动”。按 `action` 处理即可；`error` 才需要优先解决。

**Q13：可以在服务器/无图形界面环境用吗？**
可以，Hub 和控制台都是本机 HTTP；但没有浏览器时只能用 CLI。图谱视图需要浏览器。

**Q14：支持 Windows 吗？**
当前主要验证 macOS，Linux 可用；Windows 没有完整验证。建议在 WSL 中按 Linux 方式使用。

**Q15：升级会丢数据吗？**
不会。升级只替换代码和依赖，`~/.agent-memory` 下的数据保留。仍建议升级前备份。

### 14.2 术语表

| 术语 | 含义 |
|---|---|
| Hub | 本机记忆服务，默认 `127.0.0.1:8787` |
| Agent | 接入 Hub 的 AI 助手，如 Claude Code、Codex |
| 事件 / Event | 一轮原始对话，不可改写 |
| 记忆 / Memory | 从对话中理解出的长期事实、决定、偏好等 |
| 认知提交 / Cognitive commit | 一次提取产生的变更记录 |
| 证据 / Evidence | 记忆所依据的原文逐字引用 |
| 实体 / Entity | 人、项目、模块、工具、组织、概念 |
| 经历 / Episode | 跨多轮的目标、步骤和结果 |
| 整合认识 / Insight | 从多条记忆提炼出的更高层认识 |
| 空间 / Space | `user/shared`、`project/...` 或 Agent 私有 |
| 弃用 / Deprecate | 软删除，保留历史和可撤销 |
| 水位 / Watermark | Neo4j 已追到的 Git 提交 |
| 召回 / Recall | 每轮开始前取回相关记忆 |
| 捕获 / Capture | 每轮结束后保存原始对话 |
| Hook | Agent 在特定事件调用 Alma 的机制 |
| Spool | Hub 不可达时的本地暂存队列 |

### 14.3 命令速查

```bash
# 服务
mem start | stop | status | ui | doctor | selftest
mem service install | uninstall | status

# 记忆
mem remember "内容" --scope user|project --type fact
mem recall "查询"
mem show <记忆ID>
mem correct <记忆ID> "完整的新内容"
mem forget <记忆ID> [--reason "..."]
mem undo <记忆ID>
mem forget-event <事件ID>

# 项目
mem projects
mem projects attach <项目ID> <文件夹>

# 模型
mem model status | presets
mem model use <预设> --key <Key>
mem model set --url <URL> --model <模型> --key <Key> --name <名称>
mem model embedding <提供方> <模型>
mem model test extract|consolidate|embedding

# 数据与索引
mem db status | install | start | stop
mem db connect --uri bolt://127.0.0.1:7687 --user neo4j --password <密码>
mem rebuild [--vectors]
mem sync | pull | push
mem process
mem consolidate

# 备份与恢复
mem backup <空目录>
mem restore <备份目录> <新的home目录>

# 配置与 Agent
mem config show
mem config set recall.max_items 6
mem config set model_budget.daily_calls 200
mem connect claude|codex|cursor|openclaw|dsh|generic --name <名称>
mem connect <agent> --remove
mem uninstall --yes
```

### 14.4 常用配置键

| 键 | 默认值 | 作用 |
|---|---|---|
| `recall.max_items` | 8 | 每轮最多注入几条记忆 |
| `recall.max_chars` | 2400 | 每轮注入的字符预算 |
| `recall.min_relevance` | 0.18 | 低于此相关度不注入 |
| `recall.dedup_hours` | 24 | 同一会话内不重复注入的窗口 |
| `recall.raw_items` | 2 | 深度回忆时最多带几条原文 |
| `embedding.wait_seconds` | 1.2 | 每轮等待向量的上限 |
| `embedding.min_similarity` | 0.40 | 向量召回的最低相似度 |
| `embedding.backfill_batch` | 16 | 后台每批补算多少条向量 |
| `extract.top_k` | 12 | 提取时参考多少条旧记忆 |
| `extract.max_turn_chars` | 12000 | 单轮送入模型的最大字符 |
| `consolidate.hour` | 3 | 每晚整理的本地时间 |
| `sync.pull_hours` | 4 | 自动拉取间隔 |
| `sync.push_daily` | true | 每晚整理后是否推送 |
| `capture.backfill_days` | 0 | 接入时回溯多少天历史会话 |
| `capture.scan_days` | 7 | 扫描漏捕获对话的天数 |
| `model_budget.daily_calls` | 无 | 每日模型调用上限 |
| `model_budget.daily_tokens` | 无 | 每日 Token 上限 |

修改：`mem config set <键> <值>`；恢复默认：`mem config reset`。

### 14.5 数据目录地图

```text
~/.agent-memory/
├── .venv/                   Python 虚拟环境
├── repository/              Git 记忆档案（最重要）
│   ├── events/              原始对话
│   ├── memories/            当前记忆
│   ├── revisions/           历史版本
│   ├── entities/            实体
│   ├── episodes/            经历
│   ├── relations/           实体关系
│   ├── commits/             认知提交
│   ├── deprecations/        弃用记录
│   ├── projects/            项目身份
│   └── agents/              Agent 身份（不含令牌）
├── runtime.db               运行时状态、任务、配置、密钥
├── embeddings.db            向量缓存
├── agents/                  Agent 凭据（含令牌）
├── prompts/                 自定义提示词（如果导出）
├── plugins/                 OpenClaw / DSH 插件
├── integrations/            DSH 钩子配置
├── spool/                   Hub 不可达时的暂存
├── logs/
│   ├── hub.log              Hub 后端日志
│   └── hook.log             Hook 客户端日志
├── config-backups/          Agent 配置备份
├── admin-token              远程管理令牌（如果启用）
└── memhub.pid               手动启动时的进程号
```

### 14.6 最终验收清单

- [ ] 服务健康，控制台可打开。
- [ ] `mem doctor` 无 `error`，warning 已知且可解释。
- [ ] `mem db status` 的 `store` 为 `neo4j`，`in_sync` 为 `true`。
- [ ] 至少一个 Agent 完成“说一次 → 新会话答出”的闭环。
- [ ] 活动页能看到捕获、提取、召回三类记录。
- [ ] 记忆详情里的证据能回到原始对话。
- [ ] 纠正生成新版本，弃用可撤销。
- [ ] 隐私目录验证：`off` 不捕获，`local` 不发给远程模型。
- [ ] GitHub 私有仓库能正常同步；第二台设备能看到同一份记忆。
- [ ] 备份可恢复，恢复后验收通过。
- [ ] 模型 Key、Agent 令牌、admin token 都没有进入仓库或日志。

<div class="callout tip" markdown="1">
<div class="callout-title">记住这三句话就够了</div>
1. 不正常先跑 `mem doctor`，再按它给的 `action` 做。
2. 记忆错了先修正，不要删；弃用可以撤销，Git 历史一直在。
3. 敏感目录用 `off` / `local` 从源头挡住，比事后清理可靠。
</div>

<div class="manual-end">
<p><b>Alma 中英双语图文使用手册</b> · 中文版 · 对应 Alma 0.3 alpha · 2026 年 11 月</p>
<p>截图来自隔离演示环境，数据均为虚构。控制台界面目前只有中文。</p>
<p>本手册与项目代码采用 CC BY-NC 4.0 许可，不允许商用；第三方组件沿用其原许可证。</p>
</div>

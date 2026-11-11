# 接入自己的 Agent

任何能在"每轮开始前"和"每轮结束后"执行一段代码的 Agent，都可以接入 Memory Hub。

## 1. 注册身份

```bash
mem connect generic --name my-agent   # 或在管理页"接入"里注册
```

凭据写在 `~/.agent-memory/agents/my-agent.json`：

```json
{"agent_id": "my-agent@macmini", "agent_name": "my-agent", "kind": "generic", "token": "<YOUR_TOKEN>", "hub_url": "http://127.0.0.1:8787"}
```

所有请求都带上 `Authorization: Bearer <token>`。

## 2. 每轮开始前：取回记忆

```http
POST /v1/hook/recall
{"session_id": "会话ID", "prompt": "用户这一轮的输入", "cwd": "Agent 当前所在的文件夹"}
```

返回 `{"context": "<memory_context>…</memory_context>"}`。把 `context` 原样放进这一轮的上下文即可；为空时不要放。

- 默认 24 小时内、同一会话里已经给过的记忆不会重复返回；`recall.dedup_hours` 可调，深度回忆不适用该去重。
- 如果你的 Agent 只能在稍后（例如第一次工具调用时）注入，传 `"mode": "prepare"`，之后调用 `POST /v1/hook/mid {"session_id": …}` 取回。
- 官方 hook 客户端使用 2.3 秒 HTTP 超时、2.6 秒硬截止；第三方客户端可以自行决定，失败时什么都不注入，不要阻塞对话。

## 3. 每轮结束后：提交这一轮

```http
POST /v1/turns
{
  "session_id": "会话ID",
  "cwd": "Agent 当前所在的文件夹",
  "turns": [{
    "native_turn_id": "这一轮在你系统里的唯一ID",
    "user_text": "用户原话",
    "assistant_text": "Agent 的最终回复",
    "tools": [{"name": "Bash", "summary": "pnpm test (exit 0)"}],
    "occurred_at": 1767225600
  }]
}
```

同一个 `native_turn_id` 重复提交会被识别为重复，可以放心重试。

没有 transcript 文件的 Agent（例如 Trae）不需要写 parser，直接把文本提交到 `/v1/hook/capture`；没有 `transcript_path` 时，Hub 会把文本当作一轮对话：

```http
POST /v1/hook/capture
{"session_id": "会话ID", "cwd": "Agent 当前所在的文件夹",
 "text_content": "Agent 的最终回复", "last_assistant_message": "Agent 的最终回复",
 "native_turn_id": "可选的幂等ID"}
```

`text_content` 会作为回复文本保存；知道用户原话时放进 `user_text`。没有 `native_turn_id` 时 Hub 用内容哈希生成幂等键。

Hub 不可达时，可以把请求写到 `~/.agent-memory/spool/<任意名>.json`：

```json
{"agent_id": "my-agent@macmini", "action": "turns", "body": { …同上… }}
```

Hub 恢复后会自动补交。

## 4. 可选

- `POST /v1/hook/start {"session_id", "cwd"}`：会话开始时取回需要提醒用户的系统提示。
- `POST /v1/remember {"content", "cwd", "scope": "project|user", "share": false}`：明确记住一件事。`local`/`off` 目录默认只写本机私有区；`"share": true` 才写入可同步仓库。
- `POST /v1/recall {"query", "cwd"}`：主动搜索。

## 注意

- 你注入的 `<memory_context>` 如果被写回对话记录，Hub 会自动去掉，不会被当成新对话再记一遍。
- 用记忆 Hub 的模型做抽取时，Hub 会设置环境变量 `MEMHUB_DISABLE=1`；如果你的 Agent 被 Hub 借用来做抽取，请在看到这个变量时跳过记忆钩子。

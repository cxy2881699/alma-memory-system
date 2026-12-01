// Agent Memory Hub capture plugin for DeepSeek Harness (experimental).
// Per-turn recall goes through @deepseek-ai/dsh-hooks-claude-code; this plugin only captures
// finished turns, because that bridge passes an empty transcript_path to Stop hooks.
// It listens to durable session events and posts one turn to the Hub on `turn/end`.
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

export const name = "agent-memory-capture";

const MEMORY_CONTEXT_RE = /<memory_context>[\s\S]*?<\/memory_context>\s*/g;

function collectText(value, out = []) {
  if (!value) return out;
  if (typeof value === "string") {
    out.push(value);
  } else if (Array.isArray(value)) {
    for (const item of value) collectText(item, out);
  } else if (typeof value === "object") {
    if (value.type === "text-delta" && typeof value.text === "string") out.push(value.text);
    else if (value.type === "text" && typeof value.text === "string") out.push(value.text);
    else if (value.content !== undefined) collectText(value.content, out);
    else if (value.message !== undefined) collectText(value.message, out);
    else if (value.chunk !== undefined) collectText(value.chunk, out);
    else if (value.stream !== undefined) collectText(value.stream, out);
  }
  return out;
}

function sessionKey(session) {
  if (!session) return "default";
  if (typeof session === "string") return session;
  return String(session.id ?? session.sessionId ?? session.key ?? "default");
}

export function apply(ctx, config = {}) {
  const home = config.home || process.env.MEMHUB_HOME || join(homedir(), ".agent-memory");
  const agent = config.agent || "dsh";
  const turns = new Map();
  let counter = 0;

  function credentials() {
    if (process.env.MEMHUB_DISABLE) return null;
    try {
      const cfg = JSON.parse(readFileSync(join(home, "agents", `${agent}.json`), "utf8"));
      return cfg.token ? cfg : null;
    } catch {
      return null;
    }
  }

  function log(msg) {
    try {
      mkdirSync(join(home, "logs"), { recursive: true });
      writeFileSync(join(home, "logs", "dsh-plugin.log"), `${new Date().toISOString()} ${msg}\n`, { flag: "a" });
    } catch {}
  }

  async function send(cfg, body) {
    try {
      const r = await fetch((cfg.hub_url || "http://127.0.0.1:8787") + "/v1/turns", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${cfg.token}` },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(8000),
      });
      if (!r.ok && r.status >= 500) throw new Error(`HTTP ${r.status}`);
    } catch (e) {
      log(`capture failed, spooled: ${e}`);
      try {
        mkdirSync(join(home, "spool"), { recursive: true });
        writeFileSync(join(home, "spool", `${(Date.now() / 1000).toFixed(6)}-dsh${process.pid}.json`),
          JSON.stringify({ agent_id: cfg.agent_id, action: "turns", body }), { mode: 0o600 });
      } catch {}
    }
  }

  ctx.on("session/event", (session, event) => {
    try {
      const key = sessionKey(session);
      const type = event?.type;
      if (type === "turn/start") {
        turns.set(key, { user: [], assistant: [], tools: [], cwd: session?.header?.cwd || session?.cwd || session?.workingDirectory || "" });
        return;
      }
      const turn = turns.get(key);
      if (!turn) return;
      if (type === "user/message") {
        if (event?.data?.source?.kind && event.data.source.kind !== "user") return;
        turn.user.push(...collectText(event.data));
      } else if (type === "assistant/message") {
        turn.assistant.push(...collectText(event.data));
      } else if (type === "tool/call") {
        turn.tools.push({ name: String(event?.data?.name || event?.data?.tool || "tool"),
                          arguments: event?.data?.input ?? event?.data?.arguments ?? {},
                          result: event?.data?.result ?? event?.data?.output ?? "" });
      } else if (type === "turn/end") {
        turns.delete(key);
        const user = turn.user.join("\n").replace(MEMORY_CONTEXT_RE, "").trim();
        const cfg = credentials();
        if (!user || !cfg) return;
        counter += 1;
        void send(cfg, {
          session_id: key,
          cwd: turn.cwd || process.cwd(),
          turns: [{
            native_turn_id: String(event?.data?.turnId ?? event?.id ?? `${Date.now()}-${counter}`),
            occurred_at: Date.now() / 1000,
            user_text: user,
            assistant_text: turn.assistant.join("").replace(MEMORY_CONTEXT_RE, "").trim(),
            tools: turn.tools,
          }],
        });
      }
    } catch (e) {
      log(`event handling failed: ${e}`);
    }
  });
}

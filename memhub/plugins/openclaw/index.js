// Agent Memory Hub plugin for OpenClaw: per-turn recall (before_prompt_build) and capture (agent_end).
// Credentials come from <home>/agents/openclaw.json written by `mem connect openclaw`.
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const RECALL_TIMEOUT_MS = 1500;
const CAPTURE_TIMEOUT_MS = 8000;
const MEMORY_CONTEXT_RE = /<memory_context>[\s\S]*?<\/memory_context>\s*/g;
const SKIP_TRIGGERS = new Set(["heartbeat", "cron", "schedule", "timer"]);

function homeOf(pluginConfig) {
  return pluginConfig?.home || process.env.MEMHUB_HOME || join(homedir(), ".agent-memory");
}

function loadConfig(home) {
  if (process.env.MEMHUB_DISABLE) return null;
  try {
    const cfg = JSON.parse(readFileSync(join(home, "agents", "openclaw.json"), "utf8"));
    return cfg.token ? { hub: cfg.hub_url || "http://127.0.0.1:8787", token: cfg.token, agentId: cfg.agent_id } : null;
  } catch {
    return null;
  }
}

function log(home, msg) {
  try {
    mkdirSync(join(home, "logs"), { recursive: true });
    writeFileSync(join(home, "logs", "openclaw-plugin.log"), `${new Date().toISOString()} ${msg}\n`, { flag: "a" });
  } catch {}
}

async function post(cfg, path, body, timeoutMs) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(cfg.hub + path, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${cfg.token}` },
      body: JSON.stringify(body),
      signal: ctrl.signal,
    });
    if (!r.ok) throw Object.assign(new Error(`HTTP ${r.status}`), { status: r.status });
    return await r.json();
  } finally {
    clearTimeout(timer);
  }
}

function spool(home, cfg, body) {
  try {
    const dir = join(home, "spool");
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, `${(Date.now() / 1000).toFixed(6)}-oc${process.pid}.json`),
      JSON.stringify({ agent_id: cfg.agentId, action: "turns", body }), { mode: 0o600 });
  } catch (e) {
    log(home, `spool failed: ${e}`);
  }
}

function textOf(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content.filter((b) => b && b.type === "text" && typeof b.text === "string").map((b) => b.text).join("\n");
}

const clean = (text) => (text || "").replace(MEMORY_CONTEXT_RE, "").trim();
const sessionIdOf = (ctx) => String(ctx?.sessionKey || ctx?.sessionId || "default");
const cwdOf = (ctx) => String(ctx?.workspaceDir || ctx?.cwd || "");

function isBackground(ctx) {
  if (ctx?.trigger && SKIP_TRIGGERS.has(String(ctx.trigger))) return true;
  if (ctx?.jobId) return true;
  return ctx?.inputProvenance?.kind === "internal_system";
}

export default {
  id: "agent-memory",
  name: "Agent Memory",
  description: "Cross-agent memory: injects relevant memories each turn and captures finished turns.",
  register(api) {
    const home = homeOf(api?.pluginConfig);

    api.on("before_prompt_build", async (event, ctx) => {
      if (isBackground(ctx)) return;
      const cfg = loadConfig(home);
      if (!cfg) return;
      const prompt = typeof event?.currentUserMessage === "string" ? event.currentUserMessage : event?.prompt;
      if (!prompt || !String(prompt).trim()) return;
      try {
        const res = await post(cfg, "/v1/hook/recall", {
          session_id: sessionIdOf(ctx), prompt: clean(String(prompt)).slice(0, 8000), cwd: cwdOf(ctx), mode: "inject",
        }, RECALL_TIMEOUT_MS);
        if (res && res.context) return { prependContext: res.context };
      } catch (e) {
        log(home, `recall failed: ${e}`);
      }
    });

    api.on("agent_end", async (event, ctx) => {
      if (!event?.success || isBackground(ctx)) return;
      const cfg = loadConfig(home);
      if (!cfg) return;
      const messages = Array.isArray(event.messages) ? event.messages : [];
      let lastUser = -1;
      let userCount = 0;
      messages.forEach((m, i) => {
        if (m && m.role === "user") {
          lastUser = i;
          userCount += 1;
        }
      });
      if (lastUser < 0) return;
      const user = clean(textOf(messages[lastUser].content));
      if (!user) return;
      const assistant = [];
      const tools = [];
      const calls = new Map();
      for (const m of messages.slice(lastUser + 1)) {
        if (m?.role === "toolResult" || m?.role === "tool") {
          // Results arrive as their own messages, paired with the call by id.
          const call = calls.get(String(m.toolCallId || m.tool_call_id || ""));
          if (call) {
            call.result = textOf(m.content);
            if (m.isError) call.error = true;
          }
          continue;
        }
        if (m?.role !== "assistant") continue;
        const t = clean(textOf(m.content));
        if (t) assistant.push(t);
        for (const b of Array.isArray(m.content) ? m.content : []) {
          if (b && (b.type === "toolCall" || b.type === "tool_use")) {
            const call = { name: String(b.name || "tool"), arguments: b.arguments || b.input || {}, result: "" };
            tools.push(call);
            if (b.id) calls.set(String(b.id), call);
          }
        }
      }
      const session = sessionIdOf(ctx);
      const turnIndex = userCount - 1;
      const nativeTurn = messages[lastUser].id ? String(messages[lastUser].id) : `u${turnIndex}`;
      const body = {
        session_id: session,
        cwd: cwdOf(ctx),
        turns: [{
          native_turn_id: createHash("sha256").update(`${session}|${nativeTurn}`).digest("hex").slice(0, 24),
          turn_index: turnIndex,
          occurred_at: Date.now() / 1000,
          user_text: user,
          assistant_text: assistant.join("\n"),
          tools,
        }],
      };
      try {
        await post(cfg, "/v1/turns", body, CAPTURE_TIMEOUT_MS);
      } catch (e) {
        if (e && e.status && e.status >= 400 && e.status < 500) log(home, `capture rejected: ${e}`);
        else {
          log(home, `capture failed, spooled: ${e}`);
          spool(home, cfg, body);
        }
      }
    });
  },
};

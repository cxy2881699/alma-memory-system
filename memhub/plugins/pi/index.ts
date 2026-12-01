// Agent Memory Hub extension for Pi coding agent.
// Injects recalled memory into the system prompt before each turn (before_agent_start)
// and captures finished turns (turn_end). No third-party deps — only node built-ins + fetch.
//
// Install: mem connect pi
// Or manually: copy this directory to ~/.pi/agent/extensions/alma-memory/
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const RECALL_TIMEOUT_MS = 1500;
const CAPTURE_TIMEOUT_MS = 8000;
const MEMORY_CONTEXT_RE = /<memory_context>[\s\S]*?<\/memory_context>\s*/g;
const SKIP_SECTION_NAME = "alma_memory";

type Cfg = { hub: string; token: string; agentId: string };

function defaultHome(): string {
  return process.env.MEMHUB_HOME ?? join(homedir(), ".agent-memory");
}

function loadConfig(home: string): Cfg | null {
  if (process.env.MEMHUB_DISABLE) return null;
  try {
    const raw = JSON.parse(readFileSync(join(home, "agents", "pi.json"), "utf8"));
    if (!raw?.token) return null;
    return { hub: raw.hub_url ?? "http://127.0.0.1:8787", token: raw.token, agentId: raw.agent_id ?? "pi" };
  } catch {
    return null;
  }
}

function log(home: string, msg: string): void {
  try {
    mkdirSync(join(home, "logs"), { recursive: true });
    writeFileSync(join(home, "logs", "pi-plugin.log"),
      `${new Date().toISOString()} ${msg}\n`, { flag: "a" });
  } catch {}
}

async function post(cfg: Cfg, path: string, body: unknown, timeoutMs: number): Promise<Record<string, unknown>> {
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
    return (await r.json()) as Record<string, unknown>;
  } finally {
    clearTimeout(timer);
  }
}

function spool(home: string, cfg: Cfg, body: unknown): void {
  try {
    const dir = join(home, "spool");
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, `${(Date.now() / 1000).toFixed(6)}-pi${process.pid}.json`),
      JSON.stringify({ agent_id: cfg.agentId, action: "turns", body }), { mode: 0o600 });
  } catch (e) {
    log(home, `spool failed: ${e}`);
  }
}

// Extract plain text from an AgentMessage content array.
function textOf(content: Array<{ type: string; text?: string } | unknown> | string | undefined): string {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .filter((b): b is { type: "text"; text: string } => typeof b === "object" && b !== null &&
      (b as Record<string, unknown>).type === "text" && typeof (b as Record<string, unknown>).text === "string")
    .map((b) => b.text)
    .join("\n");
}

const clean = (t: string) => (t ?? "").replace(MEMORY_CONTEXT_RE, "").trim();

export default function almaMemoryExtension(pi: ExtensionAPI): void {
  const home = defaultHome();

  // ── recall: inject memory context before each turn ───────────────────────
  pi.on("before_agent_start", async (event, ctx) => {
    if (event.messageType !== "user") return;
    const prompt = clean(event.prompt);
    if (!prompt) return;
    const cfg = loadConfig(home);
    if (!cfg) return;
    try {
      const res = await post(cfg, "/v1/hook/recall", {
        session_id: ctx.sessionManager.sessionId,
        prompt: prompt.slice(0, 8000),
        cwd: ctx.cwd,
        mode: "inject",
      }, RECALL_TIMEOUT_MS);
      const context = typeof res.context === "string" && res.context.trim() ? res.context : null;
      if (context) {
        // Additive injection via sections — composable with other extensions.
        // The section name alma_memory must match /^[a-z][a-z0-9_-]*$/ per Pi's validator.
        event.systemPromptOptions.sections[SKIP_SECTION_NAME] = context;
      }
    } catch (e) {
      log(home, `recall failed: ${e}`);
    }
  });

  // ── capture: record finished turns ──────────────────────────────────────
  pi.on("turn_end", async (event, ctx) => {
    const cfg = loadConfig(home);
    if (!cfg) return;

    // The assistant message for this turn.
    const assistantText = clean(textOf(event.message.content as Parameters<typeof textOf>[0]));

    // The last user message is the last user-role entry in the context messages.
    // event.context.contextMessages is the full context sent to the LLM this turn.
    const contextMsgs = event.context.contextMessages;
    let userText = "";
    for (let i = contextMsgs.length - 1; i >= 0; i--) {
      const m = contextMsgs[i];
      if (m && (m as Record<string, unknown>).role === "user") {
        userText = clean(textOf((m as Record<string, unknown>).content as Parameters<typeof textOf>[0]));
        if (userText) break;
      }
    }

    if (!userText) return; // Skip tool-only or empty turns

    const tools = event.toolResults.map((tr) => {
      const name = String((tr as Record<string, unknown>).toolName ??
        (tr as Record<string, unknown>).name ?? "tool");
      const input = (tr as Record<string, unknown>).toolInput ??
        (tr as Record<string, unknown>).input ?? {};
      const result = (tr as Record<string, unknown>).content ??
        (tr as Record<string, unknown>).result ?? (tr as Record<string, unknown>).output ?? "";
      // The Hub keeps only what locates the call, plus the complete result.
      return { name, arguments: input, result, error: Boolean((tr as Record<string, unknown>).isError) };
    });

    const sessionId = ctx.sessionManager.sessionId ?? "unknown";
    const nativeTurnId = createHash("sha256")
      .update(`${sessionId}|${event.turnIndex}`)
      .digest("hex")
      .slice(0, 24);

    const body = {
      session_id: sessionId,
      cwd: ctx.cwd,
      turns: [{
        native_turn_id: nativeTurnId,
        turn_index: event.turnIndex,
        occurred_at: Date.now() / 1000,
        user_text: userText,
        assistant_text: assistantText,
        tools,
      }],
    };

    try {
      await post(cfg, "/v1/turns", body, CAPTURE_TIMEOUT_MS);
    } catch (e: unknown) {
      const status = (e as Record<string, unknown>)?.status;
      if (typeof status === "number" && status >= 400 && status < 500) {
        log(home, `capture rejected: ${e}`);
      } else {
        log(home, `capture failed, spooled: ${e}`);
        spool(home, cfg, body);
      }
    }
  });

  log(home, `plugin loaded (agent=pi)`);
}

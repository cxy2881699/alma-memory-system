"""Transcript parsers for agents whose Stop hook only provides a transcript path.

Each parser returns {"session", "cwd", "mtime", "turns": [turn...]} where a turn is
{"native_turn_id", "user", "assistant", "final", "tools", "ts", "complete"}.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator

from .text import strip_memory_context, truncate

USER_QUERY_RE = re.compile(r"<user_query>\s*(.*?)\s*</user_query>", re.S)
CURSOR_TS_RE = re.compile(r"<timestamp>(.*?)\((UTC)([+-])(\d{1,2})(?::?(\d{2}))?\)\s*</timestamp>")
CURSOR_AUTOMATED = ("Perform any necessary follow-up actions",)
CLAUDE_SKIP_PREFIXES = ("<local-command", "<command-name>", "<command-message>", "Caveat:", "<system-reminder>")


def _ts(value, default: float) -> float:
    if isinstance(value, (int, float)):
        return float(value) / (1000.0 if value > 1e11 else 1.0)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return default


def _lines(path: str) -> Iterator[dict]:
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                yield value


def _turn(tid: str, user: str, ts: float) -> dict:
    return {"native_turn_id": tid, "user": user, "assistant": [], "final": [], "tools": [], "ts": ts, "complete": False}


def parse_claude(path: str) -> dict | None:
    mtime = os.path.getmtime(path)
    sid, cwd, turns = None, None, []
    for o in _lines(path):
        if o.get("isSidechain") or o.get("isCompactSummary") or o.get("isMeta"):
            continue
        sid = sid or o.get("sessionId")
        cwd = cwd or o.get("cwd")
        msg = o.get("message") or {}
        content = msg.get("content")
        if o.get("type") == "user":
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                if content and all(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                    if turns and turns[-1]["tools"]:
                        for b in content:
                            c = b.get("content")
                            if isinstance(c, list):
                                c = " ".join(x.get("text", "") for x in c if isinstance(x, dict))
                            turns[-1]["tools"][-1]["summary"] += " → " + truncate(str(c or ""), 300)
                    continue
                text = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
            else:
                continue
            text = strip_memory_context(text)
            if not text or text.startswith(CLAUDE_SKIP_PREFIXES):
                continue
            if turns:
                turns[-1]["complete"] = True
            turns.append(_turn(o.get("uuid") or str(len(turns)), text, _ts(o.get("timestamp"), mtime)))
        elif o.get("type") == "assistant" and turns and isinstance(content, list):
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and b.get("text"):
                    turns[-1]["assistant"].append(b["text"])
                elif b.get("type") == "tool_use":
                    turns[-1]["tools"].append({"name": str(b.get("name") or "tool"),
                                               "summary": truncate(json.dumps(b.get("input") or {}, ensure_ascii=False), 400)})
    if not turns:
        return None
    return {"session": sid or Path(path).stem, "cwd": cwd, "turns": turns, "mtime": mtime}


def _codex_tool(it: dict) -> dict | None:
    t = it.get("type")
    if t == "CommandExecution":
        pc = it.get("parsed_cmd") or []
        cmd = pc[0].get("cmd") if pc and isinstance(pc[0], dict) else " ".join(it.get("command") or [])
        return {"name": "exec", "summary": truncate(f"{cmd} (exit {it.get('exit_code')})", 400)}
    if t == "FileChange":
        return {"name": "edit", "summary": truncate(", ".join((it.get("changes") or {}).keys()), 400)}
    if t == "McpToolCall":
        return {"name": f"mcp:{it.get('server')}.{it.get('tool')}",
                "summary": truncate(json.dumps(it.get("arguments") or {}, ensure_ascii=False), 300)}
    return None


def parse_codex(path: str) -> dict | None:
    mtime = os.path.getmtime(path)
    sid, cwd = None, None
    by_id: dict = {}
    order: list = []
    for o in _lines(path):
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        if o.get("type") == "session_meta" and sid is None:
            src = p.get("source")
            if isinstance(src, dict) and "subagent" in src:
                return None
            sid, cwd = p.get("id") or p.get("session_id"), p.get("cwd")
            continue
        if o.get("type") != "event_msg":
            continue
        tid = p.get("turn_id")
        if not tid or str(tid).startswith("external-import"):
            continue
        kind = p.get("type")
        if kind == "item_completed":
            it = p.get("item") or {}
            if tid not in by_id:
                by_id[tid] = _turn(tid, "", _ts(p.get("completed_at_ms") or o.get("timestamp"), mtime))
                order.append(tid)
            t = by_id[tid]
            texts = [c.get("text", "") for c in (it.get("content") or []) if isinstance(c, dict)]
            if it.get("type") == "UserMessage":
                t["user"] = (t["user"] + "\n" + "\n".join(texts)).strip()
            elif it.get("type") == "AgentMessage":
                (t["final"] if it.get("phase") == "final_answer" else t["assistant"]).append("\n".join(texts))
            elif tool := _codex_tool(it):
                t["tools"].append(tool)
        elif kind in ("task_complete", "turn_aborted") and tid in by_id:
            by_id[tid]["complete"] = True
            if kind == "task_complete" and p.get("last_agent_message") and not by_id[tid]["final"]:
                by_id[tid]["final"].append(p["last_agent_message"])
    turns = []
    for tid in order:
        t = by_id[tid]
        t["user"] = strip_memory_context(t["user"])
        if t["user"]:
            turns.append(t)
    if not turns:
        return None
    return {"session": sid or Path(path).name, "cwd": (cwd or "").replace("file://", ""), "turns": turns, "mtime": mtime}


def _cursor_ts(raw: str, default: float) -> float:
    m = CURSOR_TS_RE.search(raw)
    if not m:
        return default
    try:
        sign = 1 if m.group(3) != "-" else -1
        tz = timezone(sign * timedelta(hours=int(m.group(4)), minutes=int(m.group(5) or 0)))
        return datetime.strptime(m.group(1).strip(), "%A, %b %d, %Y, %I:%M %p").replace(tzinfo=tz).timestamp()
    except (ValueError, TypeError):
        return default


def _cursor_fallback_cwd(path: str) -> str | None:
    """Recover the workspace encoded as ~/.cursor/projects/<path-with-dashes>/..."""
    parts = Path(path).parts
    for index in range(len(parts) - 2):
        if parts[index] == ".cursor" and parts[index + 1] == "projects":
            slug = parts[index + 2]
            if not slug:
                return None
            if os.name == "nt" and re.match(r"^[A-Za-z]-", slug):
                drive, rest = slug.split("-", 1)
                return str(Path(f"{drive}:/{rest.replace('-', '/')}"))
            return str(Path(os.sep).joinpath(*slug.split("-")))
    return None


def parse_cursor(path: str) -> dict | None:
    mtime = os.path.getmtime(path)
    turns: list[dict] = []
    cwd = None
    cur = None  # None while inside a system-generated message whose replies are dropped
    for o in _lines(path):
        if cwd is None:
            payload = o.get("payload") if isinstance(o.get("payload"), dict) else {}
            candidate = o.get("cwd") or o.get("project_path") or o.get("workspace_root")
            candidate = candidate or payload.get("cwd") or payload.get("project_path")
            roots = o.get("workspace_roots")
            candidate = candidate or (roots[0] if isinstance(roots, list) and roots else None)
            if candidate:
                cwd = str(candidate)
        if o.get("type") == "turn_ended":
            if cur is not None:
                cur["complete"] = True
            continue
        role = o.get("role")
        content = (o.get("message") or {}).get("content") or []
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        if role == "user":
            raw = "\n".join(texts)
            if turns:
                turns[-1]["complete"] = True
            m = USER_QUERY_RE.search(raw)
            text = strip_memory_context(m.group(1)) if m else ""
            if not text or text.startswith(CURSOR_AUTOMATED):
                cur = None
                continue
            cur = _turn(str(len(turns)), text, _cursor_ts(raw, mtime))
            turns.append(cur)
        elif role == "assistant" and cur is not None:
            cur["assistant"].extend(t for t in texts if t)
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    cur["tools"].append({"name": str(b.get("name") or "tool"),
                                         "summary": truncate(json.dumps(b.get("input") or {}, ensure_ascii=False), 300)})
    if not turns:
        return None
    return {"session": Path(path).stem, "cwd": cwd or _cursor_fallback_cwd(path), "turns": turns, "mtime": mtime}


PARSERS: dict[str, Callable[[str], dict | None]] = {"claude": parse_claude, "codex": parse_codex, "cursor": parse_cursor}


def transcript_globs(kind: str, os_home: Path, codex_home: str | None = None) -> list[str]:
    if kind == "claude":
        return [str(os_home / ".claude/projects/*/*.jsonl")]
    if kind == "codex":
        base = Path(codex_home or os.environ.get("CODEX_HOME") or os_home / ".codex")
        return [str(base / "sessions/**/rollout-*.jsonl")]
    if kind == "cursor":
        return [str(os_home / ".cursor/projects/*/agent-transcripts/*/*.jsonl"),
                str(os_home / ".cursor/projects/*/agent-transcripts/*.jsonl")]
    return []

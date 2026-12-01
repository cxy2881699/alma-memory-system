"""Transcript parsers for agents whose Stop hook only provides a transcript path.

Each parser returns {"session", "cwd", "mtime", "turns": [turn...]} where a turn is
{"native_turn_id", "user", "assistant", "final", "tools", "ts", "complete"}.
"""
from __future__ import annotations

import io
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator

from . import tools as tool_records
from .text import strip_memory_context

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
    def decoded_lines(f) -> Iterator[dict]:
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

    if path.endswith(".zst"):
        import zstandard

        with open(path, "rb") as compressed:
            with zstandard.ZstdDecompressor().stream_reader(compressed) as reader:
                with io.TextIOWrapper(reader, encoding="utf-8", errors="replace") as f:
                    yield from decoded_lines(f)
        return
    with open(path, encoding="utf-8", errors="replace") as f:
        yield from decoded_lines(f)


def _turn(tid: str, user: str, ts: float) -> dict:
    return {"native_turn_id": tid, "user": user, "assistant": [], "final": [], "tools": [], "ts": ts, "complete": False}


def parse_claude(path: str) -> dict | None:
    mtime = os.path.getmtime(path)
    sid, cwd, turns = None, None, []
    # tool_use id -> the tool record its tool_result belongs to
    calls: dict[str, dict] = {}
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
                    for b in content:
                        tool = calls.get(str(b.get("tool_use_id") or ""))
                        if tool is None and turns and turns[-1]["tools"]:
                            tool = turns[-1]["tools"][-1]
                        if tool is not None:
                            tool["result"] = tool_records.record("", result=b.get("content"))["result"]
                            if b.get("is_error") is True:
                                tool["error"] = True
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
                    tool = tool_records.record(b.get("name"), b.get("input"))
                    turns[-1]["tools"].append(tool)
                    if b.get("id"):
                        calls[str(b["id"])] = tool
    if not turns:
        return None
    return {"session": sid or Path(path).stem, "cwd": cwd, "turns": turns, "mtime": mtime}


def _codex_tool(it: dict) -> dict | None:
    t = it.get("type")
    if t == "CommandExecution":
        pc = it.get("parsed_cmd") or []
        cmd = pc[0].get("cmd") if pc and isinstance(pc[0], dict) else " ".join(it.get("command") or [])
        output = str(it.get("aggregated_output") or "")
        if it.get("exit_code") is not None:
            output = f"{output}\n(exit {it.get('exit_code')})".strip()
        return tool_records.record("exec", {"command": cmd}, output, error=it.get("status") == "failed")
    if t == "FileChange":
        changes = it.get("changes") or {}
        diffs = "\n".join(f"{path}\n{(c or {}).get('unified_diff', '')}" for path, c in changes.items() if isinstance(c, dict))
        return tool_records.record("edit", {"paths": list(changes)}, "\n".join(filter(None, [str(it.get("stdout") or ""), diffs])),
                                   error=it.get("status") == "failed")
    if t == "McpToolCall":
        return tool_records.record(f"mcp:{it.get('server')}.{it.get('tool')}", it.get("arguments"), it.get("result"),
                                   error=it.get("status") == "failed")
    return None


def parse_codex(path: str) -> dict | None:
    mtime = os.path.getmtime(path)
    sid, cwd = None, None
    by_id: dict = {}
    order: list = []

    def ensure_turn(tid: str, timestamp: float) -> dict:
        if tid not in by_id:
            by_id[tid] = _turn(tid, "", timestamp)
            order.append(tid)
        return by_id[tid]

    def content_text(content, wanted: set[str]) -> str:
        if not isinstance(content, list):
            return ""
        return "\n".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") in wanted and block.get("text")
        ).strip()

    # Paginated rollouts use item_completed TurnItems. Legacy rollouts use
    # user_message/agent_message events without a turn_id on each message; the
    # surrounding task_started/task_complete events provide their boundaries.
    # Keep raw ResponseItems as a fallback because some rollouts persist message
    # content there even when the corresponding legacy event is absent.
    fallback_messages: dict[str, dict[str, list[str]]] = {}
    # Newer rollouts record some tools only as response_item calls and outputs, paired by call_id.
    # They are used for a turn only when it has no item_completed tool, so nothing is counted twice.
    fallback_tools: dict[str, list[dict]] = {}
    pending_calls: dict[str, dict] = {}
    active_tid: str | None = None
    saw_external = False

    for o in _lines(path):
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        if o.get("type") == "session_meta" and sid is None:
            src = p.get("source")
            if isinstance(src, dict) and "subagent" in src:
                # Subagent rollouts are implementation detail, not the user's conversation.
                return {"session": p.get("id") or p.get("session_id") or Path(path).stem,
                        "cwd": (p.get("cwd") or "").replace("file://", ""), "turns": [], "mtime": mtime,
                        "skip": "subagent"}
            sid, cwd = p.get("id") or p.get("session_id"), p.get("cwd")
            continue
        tid = p.get("turn_id")
        if isinstance(tid, str) and tid.startswith("external-import"):
            saw_external = True

        if o.get("type") == "response_item":
            # ResponseItems do not consistently carry a turn ID. Attribute them
            # to the active task and use them only if event_msg has no message.
            if active_tid and not active_tid.startswith("external-import"):
                kind = p.get("type")
                if kind in ("function_call", "custom_tool_call", "local_shell_call"):
                    tool = tool_records.record(p.get("name") or kind, p.get("arguments") or p.get("input") or p.get("action"))
                    fallback_tools.setdefault(active_tid, []).append(tool)
                    if p.get("call_id"):
                        pending_calls[str(p["call_id"])] = tool
                    continue
                if kind in ("function_call_output", "custom_tool_call_output"):
                    tool = pending_calls.pop(str(p.get("call_id") or ""), None)
                    if tool is not None:
                        output = p.get("output")
                        tool["result"] = tool_records.record("", result=output.get("content") if isinstance(output, dict) else output)["result"]
                    continue
                role = p.get("role")
                if role == "user":
                    text = content_text(p.get("content"), {"input_text", "text"})
                    if text:
                        fallback_messages.setdefault(active_tid, {}).setdefault("user", []).append(text)
                elif role == "assistant":
                    text = content_text(p.get("content"), {"output_text", "text"})
                    if text:
                        fallback_messages.setdefault(active_tid, {}).setdefault("assistant", []).append(text)
            continue

        if o.get("type") != "event_msg":
            continue
        tid = p.get("turn_id")
        kind = p.get("type")

        if kind in ("task_started", "turn_started"):
            active_tid = str(tid) if tid else None
            if active_tid and not active_tid.startswith("external-import"):
                ensure_turn(active_tid, _ts(p.get("started_at") or o.get("timestamp"), mtime))
            continue

        if kind in ("user_message", "agent_message"):
            # Legacy message events omit turn_id; associate them with the latest
            # task_started boundary. Use a direct ID if a producer supplies one.
            message_tid = str(tid) if tid else active_tid
            if not message_tid or message_tid.startswith("external-import"):
                continue
            turn = ensure_turn(message_tid, _ts(o.get("timestamp"), mtime))
            message = p.get("message")
            if not isinstance(message, str):
                message = ""
            if kind == "user_message":
                text = strip_memory_context(message.strip())
                if text:
                    turn["user"] = (turn["user"] + "\n" + text).strip()
            elif message.strip():
                phase = str(p.get("phase") or "").lower()
                target = turn["final"] if phase in {"final", "final_answer"} else turn["assistant"]
                target.append(message.strip())
            continue

        if not tid or str(tid).startswith("external-import"):
            continue
        if kind == "item_completed":
            it = p.get("item") or {}
            t = ensure_turn(str(tid), _ts(p.get("completed_at_ms") or o.get("timestamp"), mtime))
            texts = [c.get("text", "") for c in (it.get("content") or []) if isinstance(c, dict)]
            if it.get("type") == "UserMessage":
                t["user"] = (t["user"] + "\n" + "\n".join(texts)).strip()
            elif it.get("type") == "AgentMessage":
                (t["final"] if it.get("phase") == "final_answer" else t["assistant"]).append("\n".join(texts))
            elif tool := _codex_tool(it):
                t["tools"].append(tool)
        elif kind in ("task_complete", "turn_complete", "turn_aborted") and tid in by_id:
            by_id[tid]["complete"] = True
            if kind in ("task_complete", "turn_complete") and p.get("last_agent_message") and not by_id[tid]["final"]:
                by_id[tid]["final"].append(p["last_agent_message"])
            if active_tid == str(tid):
                active_tid = None

    # Fill only missing event messages from raw ResponseItems. This keeps
    # paginated and legacy event_msg records canonical and prevents duplicates.
    for tid, roles in fallback_messages.items():
        turn = by_id.get(tid)
        if turn is None:
            continue
        if not turn["user"] and roles.get("user"):
            turn["user"] = "\n".join(roles["user"])
        if not turn["assistant"] and not turn["final"] and roles.get("assistant"):
            turn["assistant"].extend(roles["assistant"])
    for tid, tools in fallback_tools.items():
        turn = by_id.get(tid)
        if turn is not None and not turn["tools"]:
            turn["tools"].extend(tools)

    turns = []
    for tid in order:
        t = by_id[tid]
        t["user"] = strip_memory_context(t["user"])
        if t["user"]:
            turns.append(t)
    if not turns:
        if saw_external:
            # Codex Desktop imports conversations from other harnesses; capturing them here
            # would duplicate what the original harness already recorded.
            return {"session": sid or Path(path).stem, "cwd": (cwd or "").replace("file://", ""),
                    "turns": [], "mtime": mtime, "skip": "external_import"}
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
                    # Cursor transcripts record calls but not their outputs.
                    cur["tools"].append(tool_records.record(b.get("name"), b.get("input")))
    if not turns:
        return None
    return {"session": Path(path).stem, "cwd": cwd or _cursor_fallback_cwd(path), "turns": turns, "mtime": mtime}


PARSERS: dict[str, Callable[[str], dict | None]] = {"claude": parse_claude, "codex": parse_codex, "cursor": parse_cursor}


def transcript_globs(kind: str, os_home: Path, codex_home: str | None = None) -> list[str]:
    if kind == "claude":
        return [str(os_home / ".claude/projects/*/*.jsonl")]
    if kind == "codex":
        base = Path(codex_home or os.environ.get("CODEX_HOME") or os_home / ".codex")
        return [str(base / "sessions/**/rollout-*.jsonl"),
                str(base / "sessions/**/rollout-*.jsonl.zst")]
    if kind == "cursor":
        return [str(os_home / ".cursor/projects/*/agent-transcripts/*/*.jsonl"),
                str(os_home / ".cursor/projects/*/agent-transcripts/*.jsonl")]
    return []

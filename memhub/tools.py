"""One shape for a tool call in a captured turn: what was called, on what, and what came back.

{"name": "Bash", "target": "pytest -q", "result": "...full output...", "error": true}

`target` keeps only what locates the operation (command, file path, query, URL); other arguments are
noise for memory. `result` is the complete return content. Turns captured before this format carry
{"name", "summary"}, where summary was the truncated arguments (and for Claude Code " → " plus 300
characters of output); `parts` reads both.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

# Argument names that say what an operation acted on, across harnesses.
TARGET_KEYS = ("command", "cmd", "file_path", "path", "paths", "notebook_path", "pattern", "glob", "query",
               "url", "ref_id", "skill", "subagent_type", "server", "tool")
TARGET_CHARS = 2000
# A pathological output (a binary dumped to stdout) is not worth keeping in full.
RESULT_MAX_CHARS = 2_000_000
_EXIT = re.compile(r"(?i)\b(?:exit(?:ed)?(?: with)?(?: code| status)?|exit_code|returncode)\s*[:=]?\s*(-?\d+)")
_TEST = re.compile(r"(?im)^.*\b(?:\d+ (?:passed|failed|errors?|skipped)|FAILED|PASSED|Tests?:\s+\d+).*$")
_ERROR_LINE = re.compile(r"(?im)^.*(?:Traceback \(most recent call last\)|\bError:|\bERROR\b|\bfatal:|\bpanic:|"
                         r"\b[A-Z][A-Za-z]+(?:Error|Exception)\b).*$")
_PATH = re.compile(r"(?<![\w/.])(?:~|/)[\w.\-]+(?:/[\w.\-@]+)+")
HIGHLIGHT_LINES = 12


def _text(value: Any) -> str:
    """Tool output arrives as a string, a list of content blocks, or JSON."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for block in value:
            if isinstance(block, dict):
                if block.get("type") in ("image", "input_image"):
                    parts.append("[image]")
                else:
                    parts.append(_text(block.get("text") if "text" in block else block.get("content", block)))
            else:
                parts.append(_text(block))
        return "\n".join(p for p in parts if p)
    if isinstance(value, dict) and set(value) <= {"content", "type", "text"} and "content" in value:
        return _text(value["content"])
    return json.dumps(value, ensure_ascii=False)


def target(arguments: Any) -> str:
    """The part of a call's arguments that locates the operation."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return arguments[:TARGET_CHARS]
    if not isinstance(arguments, dict):
        return ""
    parts = []
    for key in TARGET_KEYS:
        value = arguments.get(key)
        if value in (None, "", [], {}):
            continue
        shown = " ".join(map(str, value)) if isinstance(value, list) else str(value)
        parts.append(shown if key in ("command", "cmd") else f"{key}={shown}")
    return " ".join(parts)[:TARGET_CHARS]


def record(name: Any, arguments: Any = None, result: Any = None, error: bool = False) -> dict[str, Any]:
    tool: dict[str, Any] = {"name": str(name or "tool"), "target": target(arguments), "result": _text(result)[:RESULT_MAX_CHARS]}
    if error:
        tool["error"] = True
    return tool


def normalize(raw: Any) -> dict[str, Any] | None:
    """Accept a stored record, a plugin's raw {"name", "arguments", "result"} and the legacy {"name", "summary"}."""
    if not isinstance(raw, dict):
        return None
    if "arguments" in raw:
        # Plugins send the raw call; the Hub decides what of it locates the operation.
        return record(raw.get("name"), raw.get("arguments"), raw.get("result"), bool(raw.get("error")))
    if "target" in raw or "result" in raw or "result_blob" in raw:
        tool = {"name": str(raw.get("name") or "tool"), "target": str(raw.get("target") or "")[:TARGET_CHARS],
                "result": _text(raw.get("result"))[:RESULT_MAX_CHARS]}
        for key in ("result_blob", "result_chars", "error"):
            if raw.get(key):
                tool[key] = raw[key]
        return tool
    return {"name": str(raw.get("name") or "tool"), "summary": str(raw.get("summary") or "")}


def parts(tool: dict[str, Any]) -> tuple[str, str, str]:
    """(name, target, result) for either shape; a legacy summary counts as the target."""
    if "summary" in tool and "target" not in tool:
        return str(tool.get("name") or "tool"), str(tool.get("summary") or ""), ""
    return str(tool.get("name") or "tool"), str(tool.get("target") or ""), str(tool.get("result") or "")


def highlights(result: str) -> list[str]:
    """The lines that matter most in an output: exit codes, error and test-summary lines, file paths."""
    from .understood_routes import error_signatures

    found: dict[str, None] = {}
    for match in _EXIT.finditer(result):
        found[f"exit {match.group(1)}"] = None
    for pattern in (_ERROR_LINE, _TEST):
        for match in pattern.finditer(result):
            line = match.group(0).strip()[:300]
            if line:
                found[line] = None
    for signature in error_signatures(result):
        found[signature] = None
    paths = list(dict.fromkeys(_PATH.findall(result)))[:5]
    lines = list(found)[:HIGHLIGHT_LINES]
    return lines + ([f"paths: {' '.join(paths)}"] if paths else [])


def searchable(tools: Iterable[dict[str, Any]]) -> str:
    """All tool text in one string, for matching verbatim evidence quotes and entity names."""
    return "\n".join(" ".join(p for p in parts(t) if p) for t in tools)

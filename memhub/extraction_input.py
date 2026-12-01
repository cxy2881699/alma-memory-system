"""What the extraction model reads about a turn: the turn itself, whole, and the turns before it.

The turn's own user and assistant text are never cut. When a turn is too long for one request it is
split into segments, each carrying the full user text, so every part is read. Earlier turns are context
for references ("按第二个方案来"): their user text is kept whole and only the middle of long assistant
replies is dropped, never the opening or the conclusion.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from .models import SourceEvent
from . import tools as tool_records

# "继续" and harness interrupt markers carry no content of the user's own; the assistant's reply may.
_INTERRUPT = re.compile(r"\[Request interrupted by user[^\]]*\]")
_CONTINUATION = re.compile(r"^\s*(?:继续|接着|接着做|继续吧|go on|continue|keep going)?\s*[。.!！]?\s*$", re.IGNORECASE)
# Pointing back past the last few turns: worth reading further up the session.
_BACK_REFERENCE = re.compile(r"之前|刚才|刚刚|上面|前面|那个方案|那几个|讨论好的|说过的|提到的|earlier|before|above")
# Keep at least this much of each end of a cut reply, whatever the budget.
MIN_END_CHARS = 200
CONTINUATION_NOTE = "用户本轮没有新内容，只是让 Agent 继续或中断了上一步；记忆只能来自助手回复、工具结果或上下文里用户已说过的话。"


def is_continuation(text: str) -> bool:
    return bool(_CONTINUATION.fullmatch(_INTERRUPT.sub("", text or "")))


def shown_user_text(text: str) -> str:
    """The user's words without interrupt markers, which the harness wrote, not the user."""
    return _INTERRUPT.sub("", text or "").strip()


def wants_earlier(text: str) -> bool:
    return bool(_BACK_REFERENCE.search(text or ""))


def head_tail(text: str, limit: int) -> str:
    """The text, or its opening and ending with the dropped middle marked."""
    text = text or ""
    if len(text) <= limit:
        return text
    end = max(MIN_END_CHARS, limit // 2)
    if 2 * end >= len(text):
        return text
    return f"{text[:end]}\n【中间省略 {len(text) - 2 * end} 字】\n{text[-end:]}"


def tool_view(tool: dict[str, Any]) -> dict[str, Any]:
    name, target, result = tool_records.parts(tool)
    view: dict[str, Any] = {"name": name}
    if target:
        view["target"] = target
    if result:
        found = tool_records.highlights(result)
        if found:
            view["highlights"] = found
        view["result"] = result
    if tool.get("error"):
        view["error"] = True
    return view


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False))


def context_turns(previous: list[SourceEvent], tools_of: Callable[[SourceEvent], list[dict]], budget: int) -> list[dict]:
    """Earlier turns, oldest first. `previous` is newest first; the newest gets the largest share."""
    if not previous:
        return []
    spare = max(0, budget - sum(len(shown_user_text(e.user_text)) for e in previous))
    lengths = [len(e.assistant_text or "") for e in previous]
    shares = [0] * len(previous)
    # The turn just before carries most references; the rest split what it leaves, nearest first.
    shares[0] = min(lengths[0], spare if len(previous) == 1 else max(spare * 3 // 5, spare - sum(lengths[1:])))
    left = spare - shares[0]
    for i in range(1, len(previous)):
        shares[i] = min(lengths[i], left // (len(previous) - i))
        left -= shares[i]
    turns = []
    for i, event in enumerate(previous):
        item: dict[str, Any] = {"turn": -(i + 1), "user": shown_user_text(event.user_text),
                                "assistant": head_tail(event.assistant_text, shares[i])}
        tools = tools_of(event) if i == 0 else event.tools
        if tools:
            if i == 0:
                item["tools"] = [{k: v for k, v in tool_view(t).items() if k != "result"} for t in tools]
            else:
                item["tools"] = list(dict.fromkeys(tool_records.parts(t)[0] for t in tools))
        turns.append(item)
    return turns[::-1]


def _units(assistant: str, tools: list[dict], room: int) -> list[tuple[str, Any]]:
    """The turn's material in reading order, each piece no larger than `room` characters."""
    units: list[tuple[str, Any]] = []
    for paragraph in re.split(r"\n{2,}", assistant or ""):
        for start in range(0, len(paragraph), room):
            units.append(("assistant", paragraph[start:start + room]))
    for tool in tools:
        view = tool_view(tool)
        result = view.pop("result", "")
        shell = _size(view)
        if shell + len(result) <= room:
            units.append(("tool", {**view, "result": result} if result else view))
            continue
        step = max(1000, room - shell)
        pieces = [result[i:i + step] for i in range(0, len(result), step)] or [""]
        for n, piece in enumerate(pieces, 1):
            units.append(("tool", {**view, "result": piece, "part": f"{n}/{len(pieces)}"}))
    return units


def turn_segments(event: SourceEvent, tools: list[dict], room: int) -> list[dict]:
    """TURN payloads: one when the turn fits in `room` characters, else consecutive segments of it."""
    user = shown_user_text(event.user_text)
    base: dict[str, Any] = {"user": user}
    if is_continuation(event.user_text):
        base["user_note"] = CONTINUATION_NOTE
    whole = {**base, "assistant": event.assistant_text, "tools": [tool_view(t) for t in tools]}
    if _size(whole) <= room:
        return [whole]
    space = max(4000, room - _size(base))
    segments: list[dict] = []
    current: dict[str, Any] = {"assistant": [], "tools": []}
    used = 0
    for kind, unit in _units(event.assistant_text, tools, space):
        cost = len(unit) if kind == "assistant" else _size(unit)
        if used and used + cost > space:
            segments.append(current)
            current, used = {"assistant": [], "tools": []}, 0
        if kind == "assistant":
            current["assistant"].append(unit)
        else:
            current["tools"].append(unit)
        used += cost
    segments.append(current)
    total = len(segments)
    return [{**base, "assistant": "\n\n".join(s["assistant"]), "tools": s["tools"], "segment": f"{i}/{total}"}
            for i, s in enumerate(segments, 1)]

"""S1: whole-turn extraction input, tool records, blob offload."""
from __future__ import annotations

import pytest

from memhub import tools as tool_records
from memhub.extraction_input import (
    CONTINUATION_NOTE, context_turns, head_tail, is_continuation, shown_user_text, turn_segments, wants_earlier,
)
from memhub.models import SourceEvent, utcnow


def event(user: str, assistant: str = "", tools: list | None = None, n: int = 0) -> SourceEvent:
    return SourceEvent(event_id=f"evt_{n}", agent_id="claude-code@t", session_id="s", turn_index=n,
                       occurred_at=utcnow(), user_text=user, assistant_text=assistant, tools=tools or [])


def test_target_keeps_only_what_locates_the_call():
    tool = tool_records.record("Bash", {"command": "pytest -q", "timeout": 5, "description": "run"}, "3 passed")
    assert tool == {"name": "Bash", "target": "pytest -q", "result": "3 passed"}
    assert tool_records.record("Read", {"file_path": "/a/b.py", "limit": 10})["target"] == "file_path=/a/b.py"


def test_error_flag_and_content_blocks():
    tool = tool_records.record("X", None, [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}], error=True)
    assert tool["result"] == "a\nb" and tool["error"] is True


def test_normalize_reads_raw_stored_and_legacy_shapes():
    raw = tool_records.normalize({"name": "Bash", "arguments": {"command": "ls"}, "result": "out"})
    assert raw["target"] == "ls" and raw["result"] == "out"
    stored = tool_records.normalize({"name": "Bash", "target": "ls", "result": "out", "result_blob": "h"})
    assert stored["result_blob"] == "h"
    legacy = tool_records.normalize({"name": "Bash", "summary": "ls -la"})
    assert tool_records.parts(legacy) == ("Bash", "ls -la", "")
    assert tool_records.normalize("nope") is None


def test_highlights_pull_exit_code_errors_and_test_summary():
    out = "Traceback (most recent call last)\nValueError: boom\n3 failed, 2 passed\nexit code 1\nsee /tmp/a/b.log"
    found = tool_records.highlights(out)
    assert "exit 1" in found
    assert any("ValueError: boom" in line for line in found)
    assert any("3 failed" in line for line in found)
    assert any(line.startswith("paths:") for line in found)


def test_continuation_and_interrupt_markers():
    assert is_continuation("继续") and is_continuation("[Request interrupted by user]")
    assert not is_continuation("继续做阶段3")
    assert shown_user_text("[Request interrupted by user] 改成蓝色") == "改成蓝色"


def test_wants_earlier_only_for_back_references():
    assert wants_earlier("把刚才出结论的部分写成 PRD")
    assert not wants_earlier("直接修改 1+2+3")


def test_head_tail_always_keeps_both_ends_and_marks_the_cut():
    text = "H" * 500 + "m" * 4000 + "T" * 500
    cut = head_tail(text, 1000)
    assert cut.startswith("H" * 500) and cut.endswith("T" * 500) and "中间省略 4000 字" in cut
    assert head_tail("short", 1000) == "short"


def test_context_keeps_user_text_whole_and_cuts_only_assistant_middle():
    older = event("用户说了很长的一段话" * 50, "A" + "x" * 8000 + "Z", n=1)
    newer = event("按第二个方案来", "方案一\n方案二", n=2)
    turns = context_turns([newer, older], lambda e: e.tools, budget=3000)
    assert [t["turn"] for t in turns] == [-2, -1]
    assert turns[0]["user"] == older.user_text
    assert turns[0]["assistant"].startswith("A") and turns[0]["assistant"].endswith("Z")
    assert "中间省略" in turns[0]["assistant"]
    assert turns[1]["assistant"] == newer.assistant_text


def test_a_turn_that_fits_is_one_segment_and_continuation_is_noted():
    seg = turn_segments(event("继续", "done"), [], room=10000)
    assert len(seg) == 1 and "segment" not in seg[0] and seg[0]["user_note"] == CONTINUATION_NOTE


def test_long_turn_is_split_without_dropping_a_character():
    assistant = "\n\n".join(chr(65 + i % 26) * 1000 for i in range(30))
    segments = turn_segments(event("按第二个方案来", assistant), [], room=6000)
    assert len(segments) > 1
    assert {s["user"] for s in segments} == {"按第二个方案来"}
    assert [s["segment"] for s in segments] == [f"{i}/{len(segments)}" for i in range(1, len(segments) + 1)]
    assert "".join(s["assistant"] for s in segments).replace("\n", "") == assistant.replace("\n", "")


def test_long_tool_output_is_split_and_every_part_is_numbered():
    tool = {"name": "Bash", "target": "cat big", "result": "L" * 20000}
    segments = turn_segments(event("看日志", "ok"), [tool], room=6000)
    parts = [t for s in segments for t in s["tools"]]
    assert len(parts) > 1 and parts[0]["part"].startswith("1/")
    assert "".join(t["result"] for t in parts) == "L" * 20000


def test_large_tool_result_goes_to_a_blob_and_reads_back(hub):
    big = "输出" * 400
    ev = event("跑一下", "好", [{"name": "Bash", "target": "x", "result": big}, {"name": "Read", "target": "y", "result": "s"}])
    hub.repository.offload_tool_results(ev, threshold_bytes=100)
    assert "result" not in ev.tools[0] and ev.tools[0]["result_chars"] == len(big)
    assert ev.tools[1]["result"] == "s"
    assert hub.repository.resolved_tools(ev)[0]["result"] == big


def test_missing_blob_reads_as_empty_and_bad_ids_are_rejected(hub):
    ev = event("x", "y", [{"name": "Bash", "target": "", "result_blob": "0" * 64}])
    assert hub.repository.resolved_tools(ev)[0]["result"] == ""
    with pytest.raises(ValueError):
        hub.repository.get_blob("../../etc/passwd")

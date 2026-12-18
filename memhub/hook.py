"""Per-turn hook client. Standard library only; must never break or slow down the host agent.

    python -m memhub.hook <recall|mid|start|capture> --agent <name> [--home ~/.agent-memory]

Each agent kind gets its own input parsing and output format:
- claude / codex / dsh: Claude-style JSON (`hookSpecificOutput.additionalContext`).
- cursor: `beforeSubmitPrompt` cannot inject, so recall *prepares* context that the next
  `postToolUse` / `sessionStart` hook delivers as `additional_context`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

EVENT_NAMES = {"recall": "UserPromptSubmit", "mid": "PostToolUse", "start": "SessionStart"}
DEADLINES = {"recall": 2.6, "mid": 1.2, "start": 1.8, "capture": 6.0, "notify": 6.0}
_NOISE_TAGS = re.compile(
    r"<memory_context>.*?</memory_context>\s*"
    r"|<task-notification\b[^>]*>.*?(?:</task-notification>\s*|$)"
    r"|<system[-_](?:notification|reminder)\b[^>]*>.*?</system[-_](?:notification|reminder)>\s*"
    r"|<local-command-(?:stdout|stderr|caveat)\b[^>]*>.*?</local-command-(?:stdout|stderr|caveat)>\s*",
    re.S | re.IGNORECASE,
)


class Deadline(Exception):
    pass


def _alarm(seconds: float) -> None:
    def handler(signum, frame):
        raise Deadline()

    try:
        signal.signal(signal.SIGALRM, handler)
        signal.setitimer(signal.ITIMER_REAL, seconds)
    except (AttributeError, ValueError):  # Windows has no SIGALRM
        pass


def _emit(value) -> None:
    if value is not None:
        sys.stdout.write(json.dumps(value, ensure_ascii=False))
        sys.stdout.flush()


def fallback(kind: str, event: str):
    if kind == "cursor":
        return {"continue": True} if event == "recall" else {}
    if kind == "codex" and event == "capture":
        return {}
    return None


def render(kind: str, event: str, context: str):
    if kind == "cursor":
        if event == "recall":
            return {"continue": True}
        return {"additional_context": context} if context else {}
    if not context or event not in EVENT_NAMES:
        return fallback(kind, event)
    return {"hookSpecificOutput": {"hookEventName": EVENT_NAMES[event], "additionalContext": context}}


def session_of(kind: str, data: dict) -> str:
    if kind == "cursor":
        return str(data.get("conversation_id") or data.get("session_id") or "")
    return str(data.get("session_id") or data.get("sessionId") or data.get("conversation_id") or "")


def cwd_of(data: dict) -> str:
    roots = data.get("workspace_roots") or []
    return str(data.get("cwd") or (roots[0] if roots else "") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def _post(url: str, token: str, body: dict, timeout: float) -> dict:
    request = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def _spool(home: Path, config: dict, action: str, body: dict) -> None:
    spool = home / "spool"
    spool.mkdir(parents=True, exist_ok=True)
    path = spool / f"{time.time():.6f}-{os.getpid()}.json"
    payload = json.dumps({"agent_id": config["agent_id"], "action": action, "body": body}, ensure_ascii=False)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=spool, prefix=".hook-", suffix=".tmp", delete=False) as f:
            tmp = Path(f.name)
            f.write(payload)
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _log(home: Path, message: str) -> None:
    try:
        logs = home / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        path = logs / "hook.log"
        if path.exists() and path.stat().st_size > 1024 * 1024:
            os.replace(path, logs / "hook.log.1")
        with open(path, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + message + "\n")
    except OSError:
        pass


def run(event: str, agent: str, home: Path, raw: str) -> object:
    config_path = home / "agents" / f"{agent}.json"
    if not config_path.is_file():
        return None
    config = json.loads(config_path.read_text(encoding="utf-8"))
    kind = config.get("kind", "generic")
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        data = {"prompt": raw}
    if not isinstance(data, dict):
        data = {}
    if (home / "logs" / "hook-debug.on").exists():
        # Field names and sizes only, never content: enough to see what a harness actually sends.
        shape = {k: (type(v).__name__, len(v) if isinstance(v, (str, list, dict)) else v if isinstance(v, (bool, int)) else "")
                 for k, v in data.items()}
        _log(home, f"debug {event} {agent}: {json.dumps(shape, ensure_ascii=False)}")
    if kind == "claude" and data.get("cursor_version"):
        return None  # Cursor also runs ~/.claude hooks; its own hooks handle the turn
    hub, token = config.get("hub_url", "http://127.0.0.1:8787"), config["token"]
    session, cwd = session_of(kind, data), cwd_of(data)
    if event == "notify":
        # Codex's notify callback fires once per finished turn with the complete exchange,
        # so capture never depends on the rollout file format.
        if str(data.get("type") or "") != "agent-turn-complete":
            return None
        session = str(data.get("thread-id") or data.get("thread_id") or session or "")
        inputs = data.get("input-messages") or data.get("input_messages") or []
        user_text = inputs[-1] if isinstance(inputs, list) and inputs else ""
        assistant_text = str(data.get("last-assistant-message") or data.get("last_assistant_message") or "")
        if not session or not (user_text or assistant_text):
            return None
        body = {"session_id": session, "cwd": str(data.get("cwd") or cwd), "turns": [{
            "native_turn_id": str(data.get("turn-id") or data.get("turn_id") or ""),
            "occurred_at": time.time(), "user_text": str(user_text),
            "assistant_text": assistant_text, "tools": [],
        }]}
        try:
            _post(hub + "/v1/turns", token, body, 5.0)
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                _spool(home, config, "turns", body)
            _log(home, f"notify {agent}: HTTP {exc.code}")
        except Exception as exc:
            _spool(home, config, "turns", body)
            _log(home, f"notify {agent}: spooled ({type(exc).__name__})")
        return None
    if event == "capture":
        transcript_path = data.get("transcript_path") or ""
        body = {"session_id": session, "transcript_path": transcript_path, "cwd": cwd,
                "last_assistant_message": data.get("last_assistant_message") or ""}
        if not transcript_path:
            # Text-only Stop hooks (Trae, custom agents) have no transcript file. Send the turn
            # directly; the Hub accepts it through the same path as POST /v1/turns.
            body.update({
                "user_text": data.get("user_text") or data.get("prompt") or "",
                "assistant_text": data.get("assistant_text") or data.get("last_assistant_message") or "",
                "text_content": data.get("text_content") or "",
                "native_turn_id": data.get("native_turn_id") or data.get("turn_id") or "",
            })
        try:
            _post(hub + "/v1/hook/capture", token, body, 5.0)
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                _spool(home, config, "capture", body)
            _log(home, f"capture {agent}: HTTP {exc.code}")
        except Exception as exc:
            _spool(home, config, "capture", body)
            _log(home, f"capture {agent}: spooled ({type(exc).__name__})")
        return fallback(kind, event)
    if event == "recall":
        prompt = _NOISE_TAGS.sub("", data.get("prompt") or data.get("user_prompt") or data.get("message") or "").strip()
        if not prompt or not session:
            return fallback(kind, event)
        result = _post(hub + "/v1/hook/recall", token, {"session_id": session, "prompt": prompt, "cwd": cwd,
                                                       "mode": "prepare" if kind == "cursor" else "inject"}, 2.3)
        return render(kind, event, result.get("context") or "")
    if event == "mid":
        result = _post(hub + "/v1/hook/mid", token, {"session_id": session}, 1.0)
        return render(kind, event, result.get("context") or "")
    if event == "start":
        result = _post(hub + "/v1/hook/start", token, {"session_id": session, "cwd": cwd}, 1.5)
        return render(kind, event, result.get("context") or "")
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Agent Memory Hub hook")
    parser.add_argument("event", choices=["recall", "mid", "start", "capture", "notify"])
    parser.add_argument("--agent", required=True)
    parser.add_argument("--home", default=os.environ.get("MEMHUB_HOME", "~/.agent-memory"))
    args = parser.parse_args(argv)
    home = Path(args.home).expanduser()
    kind = "generic"
    try:
        kind = json.loads((home / "agents" / f"{args.agent}.json").read_text(encoding="utf-8")).get("kind", "generic")
    except (OSError, ValueError):
        pass
    if os.environ.get("MEMHUB_DISABLE"):
        _emit(fallback(kind, args.event))
        return 0
    _alarm(DEADLINES[args.event])
    try:
        _emit(run(args.event, args.agent, home, sys.stdin.read()))
    except Deadline:
        _log(home, f"{args.event} {args.agent}: deadline")
        _emit(fallback(kind, args.event))
    except Exception as exc:
        _log(home, f"{args.event} {args.agent}: {type(exc).__name__}: {exc}")
        _emit(fallback(kind, args.event))
    finally:
        try:
            signal.setitimer(signal.ITIMER_REAL, 0)
        except (AttributeError, ValueError):
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

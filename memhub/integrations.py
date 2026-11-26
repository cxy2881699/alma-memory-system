"""Connect agents to the Hub: write each harness's own hook format, back up what we touch.

Every managed hook command contains "memhub.hook", which is how we find and remove our entries
without disturbing the user's own hooks.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

MARK = "memhub.hook"
PLUGIN_SOURCE = Path(__file__).parent / "plugins"
SUPPORTED = ("claude", "codex", "cursor", "openclaw", "dsh", "pi")
DISPLAY = {"claude": "Claude Code", "codex": "Codex", "cursor": "Cursor", "openclaw": "OpenClaw（小龙虾）", "dsh": "DeepSeek Harness", "pi": "Pi coding agent"}
DEFAULT_NAMES = {"claude": "claude-code", "codex": "codex", "cursor": "cursor", "openclaw": "openclaw", "dsh": "dsh", "pi": "pi"}


def hook_command(event: str, agent: str, hub_home: Path) -> str:
    return " ".join(shlex.quote(p) for p in [sys.executable, "-m", "memhub.hook", event, "--agent", agent, "--home", str(hub_home)])


class Backup:
    def __init__(self, hub_home: Path):
        self.dir = hub_home / "config-backups" / time.strftime("%Y%m%d-%H%M%S")
        self.files: list[dict[str, Any]] = []

    def save(self, path: Path) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        record: dict[str, Any] = {"path": str(path), "backup": None}
        if path.exists():
            target = self.dir / str(path).strip("/").replace("/", "__")
            shutil.copy2(path, target)
            record["backup"] = str(target)
        self.files.append(record)
        (self.dir / "manifest.json").write_text(json.dumps(self.files, ensure_ascii=False, indent=2), encoding="utf-8")


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} is not a JSON object")
    return value


def _write_json(path: Path, value: dict, backup: Backup) -> None:
    backup.save(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if mode is not None:
            tmp.chmod(mode)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _managed_for_agent(command: object, agent_name: str) -> bool:
    command = str(command)
    if MARK not in command:
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    for index, word in enumerate(words):
        if word == "--agent" and index + 1 < len(words):
            return words[index + 1] == agent_name
        if word.startswith("--agent="):
            return word.partition("=")[2] == agent_name
    return False


def _strip_claude_style(hooks: dict, agent_name: str) -> dict:
    cleaned: dict[str, list] = {}
    for event, groups in (hooks or {}).items():
        kept = []
        for group in groups or []:
            if not isinstance(group, dict):
                kept.append(group)
                continue
            inner = [h for h in group.get("hooks") or []
                     if not isinstance(h, dict) or not _managed_for_agent(h.get("command", ""), agent_name)]
            if inner:
                kept.append({**group, "hooks": inner})
            elif not group.get("hooks") and not _managed_for_agent(group.get("command", ""), agent_name):
                kept.append(group)
        if kept:
            cleaned[event] = kept
    return cleaned


def _claude_style(doc: dict, spec: list[tuple[str, str | None, str, int]], agent_name: str) -> dict:
    hooks = _strip_claude_style(doc.get("hooks") or {}, agent_name)
    for event, matcher, command, timeout in spec:
        group: dict[str, Any] = {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
        if matcher:
            group = {"matcher": matcher, **group}
        hooks.setdefault(event, []).append(group)
    doc = dict(doc)
    if hooks:
        doc["hooks"] = hooks
    else:
        doc.pop("hooks", None)
    return doc


def _cursor_style(doc: dict, spec: list[tuple[str, str]], agent_name: str) -> dict:
    hooks: dict[str, list] = {}
    for event, entries in (doc.get("hooks") or {}).items():
        kept = [h for h in entries or []
                if not isinstance(h, dict) or not _managed_for_agent(h.get("command", ""), agent_name)]
        if kept:
            hooks[event] = kept
    for event, command in spec:
        hooks.setdefault(event, []).append({"command": command})
    doc = dict(doc)
    doc["version"] = doc.get("version", 1)
    doc["hooks"] = hooks
    return doc


def configure(harness: str, agent_name: str, hub_home: Path, os_home: Path, remove: bool = False,
              codex_home: str | None = None) -> dict[str, Any]:
    """Install (or remove) the managed hooks for one harness. Returns what changed and what the user must do."""
    hub_home, os_home = Path(hub_home).resolve(), Path(os_home).expanduser().resolve()
    backup = Backup(hub_home)
    cmd = lambda event: hook_command(event, agent_name, hub_home)  # noqa: E731
    changed: list[str] = []
    notes: list[str] = []

    if harness == "claude":
        path = os_home / ".claude/settings.json"
        spec = [] if remove else [("UserPromptSubmit", None, cmd("recall"), 5), ("PostToolUse", "*", cmd("mid"), 5),
                                  ("Stop", None, cmd("capture"), 10), ("SessionStart", None, cmd("start"), 5)]
        _write_json(path, _claude_style(_read_json(path), spec, agent_name), backup)
        changed.append(str(path))
        notes.append("重启 Claude Code 后生效。")
    elif harness == "codex":
        base = Path(codex_home or os.environ.get("CODEX_HOME") or os_home / ".codex")
        path = base / "hooks.json"
        spec = [] if remove else [("UserPromptSubmit", None, cmd("recall"), 5), ("PostToolUse", "Bash", cmd("mid"), 5),
                                  ("Stop", None, cmd("capture"), 10), ("SessionStart", None, cmd("start"), 5)]
        _write_json(path, _claude_style(_read_json(path), spec, agent_name), backup)
        changed.append(str(path))
        notes.append("在 Codex 会话里执行一次 /hooks，信任 memhub 的钩子；不信任则不会生效。")
    elif harness == "cursor":
        path = os_home / ".cursor/hooks.json"
        spec = [] if remove else [("beforeSubmitPrompt", cmd("recall")), ("postToolUse", cmd("mid")),
                                  ("sessionStart", cmd("start")), ("stop", cmd("capture"))]
        _write_json(path, _cursor_style(_read_json(path), spec, agent_name), backup)
        changed.append(str(path))
        notes.append("重启 Cursor 后生效。Cursor 不允许在发送前注入，记忆会在 Agent 第一次调用工具时送达。")
    elif harness == "openclaw":
        changed += _configure_openclaw(hub_home, os_home, backup, remove, notes)
    elif harness == "dsh":
        changed += _configure_dsh(agent_name, hub_home, backup, remove, notes)
    elif harness == "pi":
        changed += _configure_pi(agent_name, hub_home, os_home, backup, remove, notes)
    else:
        raise ValueError(f"不支持自动接入 {harness}；可以按 docs/HOOK_PROTOCOL.md 自己接入。")
    return {"harness": harness, "agent": agent_name, "changed": changed, "backup": str(backup.dir), "notes": notes}


def _configure_openclaw(hub_home: Path, os_home: Path, backup: Backup, remove: bool, notes: list[str]) -> list[str]:
    target = hub_home / "plugins/openclaw"
    openclaw = shutil.which("openclaw")
    changed = []
    if remove:
        if openclaw:
            subprocess.run([openclaw, "plugins", "disable", "agent-memory"], capture_output=True, timeout=60)
    else:
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(PLUGIN_SOURCE / "openclaw", target)
        changed.append(str(target))
        if openclaw:
            for args in (["plugins", "install", "--link", str(target), "--force"], ["plugins", "enable", "agent-memory"]):
                result = subprocess.run([openclaw, *args], capture_output=True, text=True, timeout=120)
                if result.returncode:
                    notes.append(f"openclaw {' '.join(args)} 失败：{(result.stderr or result.stdout).strip()[:200]}")
        else:
            notes.append(f"没有找到 openclaw 命令，请手动执行：openclaw plugins install --link {target} && openclaw plugins enable agent-memory")
    path = os_home / ".openclaw/openclaw.json"
    try:
        doc = _read_json(path)
    except ValueError:
        notes.append(f"{path} 不是合法 JSON，请手动设置 plugins.entries.agent-memory.hooks.allowConversationAccess = true")
        return changed
    entries = doc.setdefault("plugins", {}).setdefault("entries", {})
    if remove:
        entries.pop("agent-memory", None)
    else:
        entry = entries.setdefault("agent-memory", {})
        entry["enabled"] = True
        entry.setdefault("hooks", {})["allowConversationAccess"] = True
        entry["config"] = {"home": str(hub_home)}
    _write_json(path, doc, backup)
    changed.append(str(path))
    notes.append("重启 OpenClaw 网关后生效。")
    return changed


def _configure_dsh(agent_name: str, hub_home: Path, backup: Backup, remove: bool, notes: list[str]) -> list[str]:
    hooks_path = hub_home / "integrations/dsh-hooks.json"
    plugin = hub_home / "plugins/dsh"
    if remove:
        for path in (hooks_path,):
            backup.save(path)
            path.unlink(missing_ok=True)
        shutil.rmtree(plugin, ignore_errors=True)
        notes.append("请从 dsh profile 的 cordis.patch.yml 中删除 agent-memory 相关两行。")
        return [str(hooks_path), str(plugin)]
    spec = [("UserPromptSubmit", None, hook_command("recall", agent_name, hub_home), 5),
            ("PostToolUse", None, hook_command("mid", agent_name, hub_home), 5),
            ("SessionStart", None, hook_command("start", agent_name, hub_home), 5)]
    _write_json(hooks_path, _claude_style({}, spec, agent_name), backup)
    if plugin.exists():
        shutil.rmtree(plugin)
    shutil.copytree(PLUGIN_SOURCE / "dsh", plugin)
    notes.append(
        "DeepSeek Harness 需要在 profile 的 cordis.patch.yml 中加入两项（实验性）：\n"
        f"  - name: '@deepseek-ai/dsh-hooks-claude-code'\n    config: {{ configPath: '{hooks_path}' }}\n"
        f"  - name: '{plugin / 'index.js'}'\n    config: {{ home: '{hub_home}', agent: '{agent_name}' }}\n"
        "前者负责每轮注入记忆，后者负责捕获对话。"
    )
    return [str(hooks_path), str(plugin)]


def _configure_pi(agent_name: str, hub_home: Path, os_home: Path, backup: Backup, remove: bool, notes: list[str]) -> list[str]:
    plugin_src = PLUGIN_SOURCE / "pi"
    plugin_dst = hub_home / "plugins/pi"
    # Pi global extensions directory: ~/.pi/agent/extensions/alma-memory/
    pi_ext_dir = os_home / ".pi" / "agent" / "extensions" / "alma-memory"
    changed = []
    if remove:
        shutil.rmtree(plugin_dst, ignore_errors=True)
        shutil.rmtree(pi_ext_dir, ignore_errors=True)
        notes.append("Pi extension 已卸载。")
        return [str(plugin_dst), str(pi_ext_dir)]
    # Copy plugin source to hub home (keeps a managed copy under agent-memory)
    if plugin_dst.exists():
        shutil.rmtree(plugin_dst)
    shutil.copytree(plugin_src, plugin_dst)
    changed.append(str(plugin_dst))
    # Install into Pi's global extensions directory so it activates for every session
    if pi_ext_dir.exists():
        shutil.rmtree(pi_ext_dir)
    shutil.copytree(plugin_src, pi_ext_dir)
    changed.append(str(pi_ext_dir))
    notes.append(
        "Pi extension 已安装到全局扩展目录。重启 Pi 后生效；\n"
        f"或在当前会话临时加载：pi --extension '{plugin_dst}'"
    )
    return changed


def detect(os_home: Path) -> list[str]:
    """Harnesses that look installed on this machine."""
    found = []
    if (os_home / ".claude").is_dir() or shutil.which("claude"):
        found.append("claude")
    if (os_home / ".codex").is_dir() or shutil.which("codex") or os.environ.get("CODEX_HOME"):
        found.append("codex")
    if (os_home / ".cursor").is_dir():
        found.append("cursor")
    if (os_home / ".openclaw").is_dir() or shutil.which("openclaw"):
        found.append("openclaw")
    if (os_home / ".dsh").is_dir() or shutil.which("dsh"):
        found.append("dsh")
    if (os_home / ".pi").is_dir() or shutil.which("pi"):
        found.append("pi")
    return found

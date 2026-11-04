"""Run the Hub as a login service (launchd on macOS, systemd --user on Linux) so it survives reboots."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

LABEL = "com.agent-memory.hub"
UNIT = "agent-memory-hub.service"


def _command(port: int) -> list[str]:
    return [sys.executable, "-m", "uvicorn", "--factory", "memhub.app:build_app", "--host", "127.0.0.1", "--port", str(port)]


def _systemd_quote(value: str | Path) -> str:
    """Quote one systemd value without invoking shell interpretation."""
    text = str(value).replace("%", "%%")
    text = (text.replace("\\", "\\\\").replace('"', '\\"')
            .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t"))
    return f'"{text}"'


def _plist_path() -> Path:
    return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def _unit_path() -> Path:
    return Path.home() / ".config/systemd/user" / UNIT


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), capture_output=True, text=True, timeout=30, check=False)


def platform() -> str:
    if sys.platform == "darwin":
        return "launchd"
    if sys.platform.startswith("linux") and shutil.which("systemctl"):
        return "systemd"
    return "none"


def installed() -> bool:
    kind = platform()
    return (kind == "launchd" and _plist_path().exists()) or (kind == "systemd" and _unit_path().exists())


def install(home: Path, port: int) -> dict:
    kind = platform()
    logs = home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    command = _command(port)
    if kind == "launchd":
        args = "".join(f"<string>{xml_escape(part)}</string>" for part in command)
        _plist_path().parent.mkdir(parents=True, exist_ok=True)
        _plist_path().write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0"><dict>\n'
            f"  <key>Label</key><string>{xml_escape(LABEL)}</string>\n"
            f"  <key>ProgramArguments</key><array>{args}</array>\n"
            f"  <key>EnvironmentVariables</key><dict><key>MEMHUB_HOME</key><string>{xml_escape(str(home))}</string>"
            f"<key>PATH</key><string>{xml_escape(os.environ.get('PATH', '/usr/bin:/bin'))}</string></dict>\n"
            "  <key>RunAtLoad</key><true/>\n  <key>KeepAlive</key><true/>\n"
            f"  <key>StandardOutPath</key><string>{xml_escape(str(logs / 'hub.log'))}</string>\n"
            f"  <key>StandardErrorPath</key><string>{xml_escape(str(logs / 'hub.log'))}</string>\n"
            "</dict></plist>\n",
            encoding="utf-8",
        )
        return start()
    if kind == "systemd":
        _unit_path().parent.mkdir(parents=True, exist_ok=True)
        _unit_path().write_text(
            "[Unit]\nDescription=Agent Memory Hub\n\n"
            f"[Service]\nEnvironment=MEMHUB_HOME={_systemd_quote(home)}\n"
            f"ExecStart={' '.join(_systemd_quote(part) for part in command)}\nRestart=always\nRestartSec=5\n\n"
            "[Install]\nWantedBy=default.target\n",
            encoding="utf-8",
        )
        _run("systemctl", "--user", "daemon-reload")
        result = _run("systemctl", "--user", "enable", "--now", UNIT)
        return {"status": "installed" if result.returncode == 0 else "failed", "detail": result.stderr.strip()[:300]}
    return {"status": "unsupported", "detail": "这个系统没有 launchd 或 systemd，请用 mem start 手动启动，或加入你自己的开机脚本。"}


def start() -> dict:
    kind = platform()
    if kind == "launchd":
        domain = f"gui/{os.getuid()}"
        _run("launchctl", "bootstrap", domain, str(_plist_path()))
        result = _run("launchctl", "kickstart", "-k", f"{domain}/{LABEL}")
        return {"status": "running" if result.returncode == 0 else "failed", "detail": result.stderr.strip()[:300]}
    if kind == "systemd":
        result = _run("systemctl", "--user", "start", UNIT)
        return {"status": "running" if result.returncode == 0 else "failed", "detail": result.stderr.strip()[:300]}
    return {"status": "unsupported"}


def stop() -> dict:
    kind = platform()
    if kind == "launchd":
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}")
        return {"status": "stopped", "detail": "下次登录或运行 mem start 时会重新启动；彻底关闭请用 mem service uninstall。"}
    if kind == "systemd":
        _run("systemctl", "--user", "stop", UNIT)
        return {"status": "stopped"}
    return {"status": "unsupported"}


def uninstall() -> dict:
    stop()
    kind = platform()
    if kind == "launchd":
        _plist_path().unlink(missing_ok=True)
    elif kind == "systemd":
        _run("systemctl", "--user", "disable", UNIT)
        _unit_path().unlink(missing_ok=True)
        _run("systemctl", "--user", "daemon-reload")
    return {"status": "uninstalled"}

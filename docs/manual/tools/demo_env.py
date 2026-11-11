#!/usr/bin/env python3
"""Create and control a disposable Alma instance for documentation screenshots.

Nothing in this module may read or write the user's real ~/.agent-memory data.
The demo home lives under /tmp, uses its own HOME, its own Neo4j port and its own
Hub port. Every entry point asserts those boundaries before doing any work.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path("/tmp/alma-manual")
HOME = ROOT / "home"
OS_HOME = ROOT / "os-home"
RUNTIME = HOME / "runtime"
HUB_PORT = 8899
NEO4J_PORT = 7699
PASSWORD = "manual-demo-only"
REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_HOME = Path.home() / ".agent-memory"
REAL_RUNTIME = REAL_HOME / "runtime"
VENV_PYTHON = REPO_ROOT / ".venv/bin/python"


def fail(message: str) -> None:
    raise SystemExit(f"demo_env: {message}")


def assert_isolated() -> None:
    for path in (ROOT, HOME, OS_HOME):
        resolved = path.resolve()
        if resolved == REAL_HOME.resolve() or REAL_HOME.resolve() in resolved.parents:
            fail(f"refusing to use the production Alma home: {resolved}")
    if HUB_PORT in (8787, 7687) or NEO4J_PORT in (8787, 7687):
        fail("demo ports overlap with production Alma")


def port_open(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def run(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, check=True, text=True, **kwargs)


def stop_pid(pid_file: Path, expected: str) -> None:
    if not pid_file.exists():
        return
    try:
        pid = int(pid_file.read_text().strip())
    except ValueError:
        pid_file.unlink(missing_ok=True)
        return
    try:
        command = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                                 capture_output=True, text=True, timeout=5, check=False).stdout
        if expected in command:
            os.kill(pid, 15)
            for _ in range(50):
                if subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode:
                    break
                time.sleep(0.1)
    except ProcessLookupError:
        pass
    pid_file.unlink(missing_ok=True)


def prepare_runtime() -> None:
    if port_open(HUB_PORT) or port_open(NEO4J_PORT):
        fail(f"demo port already in use (hub={HUB_PORT}, neo4j={NEO4J_PORT})")
    if ROOT.exists():
        shutil.rmtree(ROOT)
    HOME.mkdir(parents=True)
    OS_HOME.mkdir(parents=True)

    java = REAL_RUNTIME / "jdk/Contents/Home/bin/java"
    if not java.exists():
        java = REAL_RUNTIME / "jdk/bin/java"
    if not (REAL_RUNTIME / "neo4j/bin/neo4j").exists() or not java.exists():
        fail("the local Neo4j runtime is not installed; run mem db install first")
    RUNTIME.mkdir(parents=True)
    run(["rsync", "-a", "--exclude", "data", "--exclude", "logs", "--exclude", "run",
         f"{REAL_RUNTIME}/neo4j/", f"{RUNTIME}/neo4j/"])
    run(["rsync", "-a", f"{REAL_RUNTIME}/jdk/", f"{RUNTIME}/jdk/"])

    conf = RUNTIME / "neo4j/conf/neo4j.conf"
    settings = {
        "server.default_listen_address": "127.0.0.1",
        "server.bolt.listen_address": f":{NEO4J_PORT}",
        "server.http.enabled": "false",
        "server.https.enabled": "false",
        "server.memory.heap.initial_size": "256m",
        "server.memory.heap.max_size": "512m",
        "server.memory.pagecache.size": "256m",
        "dbms.usage_report.enabled": "false",
    }
    lines = [line for line in conf.read_text(encoding="utf-8").splitlines()
             if line.split("=", 1)[0].lstrip("#").strip() not in settings]
    conf.write_text("\n".join([*lines, *(f"{k}={v}" for k, v in settings.items())]) + "\n", encoding="utf-8")

    java_home = RUNTIME / "jdk/Contents/Home"
    if not java_home.is_dir():
        java_home = RUNTIME / "jdk"
    env = {**os.environ, "JAVA_HOME": str(java_home)}
    run([str(RUNTIME / "neo4j/bin/neo4j-admin"), "dbms", "set-initial-password", PASSWORD],
        env=env, capture_output=True)

    sys.path.insert(0, str(REPO_ROOT))
    from memhub.neo4jd import SECRET
    from memhub.runtime import RuntimeStore

    store = RuntimeStore(HOME / "runtime.db")
    try:
        store.set_secret(SECRET, PASSWORD)
        store.set_config("neo4j", {
            "mode": "external",
            "uri": f"bolt://127.0.0.1:{NEO4J_PORT}",
            "user": "neo4j",
            "database": "neo4j",
            "port": NEO4J_PORT,
        })
        store.set_config("device_name", "studio-mac")
    finally:
        store.close()

    run([str(RUNTIME / "neo4j/bin/neo4j"), "start"], env=env, capture_output=True)
    deadline = time.time() + 90
    while time.time() < deadline:
        if port_open(NEO4J_PORT):
            break
        time.sleep(1)
    else:
        fail("demo Neo4j did not start on port 7699")
    print(json.dumps({"status": "prepared", "home": str(HOME), "neo4j": f"bolt://127.0.0.1:{NEO4J_PORT}"}))


def stop_neo4j() -> None:
    binary = RUNTIME / "neo4j/bin/neo4j"
    java_home = RUNTIME / "jdk/Contents/Home"
    if not java_home.is_dir():
        java_home = RUNTIME / "jdk"
    if binary.exists():
        subprocess.run([str(binary), "stop"], env={**os.environ, "JAVA_HOME": str(java_home)},
                       capture_output=True, text=True, timeout=120, check=False)


def start_hub() -> None:
    if port_open(HUB_PORT):
        fail(f"port {HUB_PORT} is already in use")
    if not (HOME / "runtime.db").exists():
        fail("demo home is not prepared; run prepare first")
    pid_file = ROOT / "hub.pid"
    log = open(ROOT / "hub.log", "a", encoding="utf-8")
    env = {
        **os.environ,
        "HOME": str(OS_HOME),
        "CODEX_HOME": str(OS_HOME / ".codex"),
        "MEMHUB_HOME": str(HOME),
        "MEMHUB_WORKER": "0",
        "PYTHONPATH": str(REPO_ROOT),
    }
    process = subprocess.Popen(
        [str(VENV_PYTHON), "-m", "uvicorn", "--factory", "memhub.app:build_app",
         "--host", "127.0.0.1", "--port", str(HUB_PORT), "--log-level", "warning"],
        cwd=str(REPO_ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    pid_file.write_text(str(process.pid))
    for _ in range(80):
        try:
            import urllib.request
            with urllib.request.urlopen(f"http://127.0.0.1:{HUB_PORT}/health", timeout=1) as response:
                data = json.loads(response.read())
            if data.get("device") != "studio-mac":
                fail(f"unexpected demo device identity: {data.get('device')}")
            print(json.dumps({"status": "running", "pid": process.pid, "url": f"http://127.0.0.1:{HUB_PORT}/admin"}))
            return
        except Exception:
            time.sleep(0.25)
    fail("demo Hub did not become healthy")


def down() -> None:
    stop_pid(ROOT / "hub.pid", "memhub.app:build_app")
    stop_neo4j()
    print(json.dumps({"status": "stopped"}))


def clean() -> None:
    down()
    if ROOT.exists():
        shutil.rmtree(ROOT)
    print(json.dumps({"status": "cleaned"}))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "up", "down", "clean", "status"])
    args = parser.parse_args()
    assert_isolated()
    if args.action == "prepare":
        prepare_runtime()
    elif args.action == "up":
        start_hub()
    elif args.action == "down":
        down()
    elif args.action == "clean":
        clean()
    else:
        print(json.dumps({
            "root": str(ROOT), "hub_port": HUB_PORT, "neo4j_port": NEO4J_PORT,
            "hub_running": port_open(HUB_PORT), "neo4j_running": port_open(NEO4J_PORT),
        }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

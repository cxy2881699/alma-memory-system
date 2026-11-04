"""Run Neo4j on this machine so users never have to.

- Docker present: a container whose data lives under <home>/neo4j-data.
- Otherwise: Neo4j Community plus a Java 21 runtime downloaded into <home>/runtime and started as a
  background process by the Hub (no administrator rights needed).
- An existing Neo4j can be used instead with `mem db connect`.
Neo4j is GPLv3 and is never bundled with this package; it is downloaded on the user's machine.
"""
from __future__ import annotations

import os
import platform
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import httpx

NEO4J_VERSIONS = ("2026.10.0", "2026.09.0", "2026.08.0", "5.26.0")
CONTAINER = "agent-memory-neo4j"
SECRET = "neo4j:password"
CONF = {
    "server.default_listen_address": "127.0.0.1",
    "server.http.enabled": "false",
    "server.https.enabled": "false",
    "server.memory.heap.initial_size": "512m",
    "server.memory.heap.max_size": "1g",
    "server.memory.pagecache.size": "512m",
    "dbms.usage_report.enabled": "false",
}


def _free_port(start: int = 7687) -> int:
    for port in range(start, start + 50):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError("没有可用的本机端口")


def _download(url: str, dest: Path, log: Callable[[str], None]) -> None:
    """Download a .tar.gz and unpack it into dest, dropping the top-level folder."""
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".tar.gz") as tmp:
        with httpx.stream("GET", url, follow_redirects=True, timeout=600) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes(1 << 20):
                tmp.write(chunk)
        tmp.flush()
        log(f"  已下载 {url.rsplit('/', 1)[-1]}（{tmp.tell() >> 20} MB）")
        subprocess.run(["tar", "-xzf", tmp.name, "-C", str(dest), "--strip-components=1"], check=True)


class Neo4jRuntime:
    def __init__(self, home: Path, runtime):
        self.home = home
        self.runtime = runtime
        self.root = home / "runtime"

    # ------------------------------------------------------------------ configuration
    @property
    def config(self) -> dict[str, Any]:
        return self.runtime.get_config("neo4j", {}) or {}

    def configured(self) -> bool:
        return bool(self.config.get("uri"))

    @property
    def database(self) -> str:
        return self.config.get("database") or "neo4j"

    def driver(self):
        from neo4j import GraphDatabase

        cfg = self.config
        return GraphDatabase.driver(cfg["uri"], auth=(cfg.get("user") or "neo4j", self.runtime.get_secret(SECRET) or ""),
                                    connection_timeout=3, max_connection_lifetime=3600, notifications_min_severity="OFF")

    def healthy(self) -> bool:
        if not self.configured():
            return False
        try:
            with self.driver() as driver:
                driver.verify_connectivity()
            return True
        except Exception:
            return False

    def connect(self, uri: str, user: str, password: str, database: str = "neo4j") -> dict[str, Any]:
        """Use an existing Neo4j. Nothing is saved unless the connection works, so a typo never breaks the current one."""
        from neo4j import GraphDatabase

        try:
            with GraphDatabase.driver(uri, auth=(user, password), connection_timeout=5) as driver:
                driver.verify_connectivity()
                driver.execute_query("RETURN 1", database_=database)
        except Exception as exc:
            raise RuntimeError(f"无法连接 {uri}（{type(exc).__name__}），请检查地址、账号、密码和数据库名") from exc
        self.runtime.set_secret(SECRET, password)
        self.runtime.set_config("neo4j", {"mode": "external", "uri": uri, "user": user, "database": database})
        return self.status()

    # ------------------------------------------------------------------ managed install
    @property
    def neo4j_home(self) -> Path:
        return self.root / "neo4j"

    def _java_home(self) -> Path:
        mac = self.root / "jdk" / "Contents" / "Home"
        return mac if mac.is_dir() else self.root / "jdk"

    def _env(self) -> dict[str, str]:
        return {**os.environ, "JAVA_HOME": str(self._java_home())}

    @staticmethod
    def docker_available() -> bool:
        if not shutil.which("docker"):
            return False
        return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0

    def install(self, log: Callable[[str], None] = print, prefer_docker: bool = True) -> dict[str, Any]:
        """Idempotent: reuses whatever is already installed and only starts it."""
        if self.config.get("mode") == "external":
            return self.status()
        password = self.runtime.get_secret(SECRET) or secrets.token_urlsafe(18)
        self.runtime.set_secret(SECRET, password)
        mode = self.config.get("mode") or ("docker" if prefer_docker and self.docker_available() else "native")
        port = int(self.config.get("port") or _free_port())
        if mode == "native":
            self._install_native(password, port, log)
        self.runtime.set_config("neo4j", {"mode": mode, "uri": f"bolt://127.0.0.1:{port}", "user": "neo4j",
                                          "database": "neo4j", "port": port})
        self.start(log)
        return self.status()

    def _install_native(self, password: str, port: int, log: Callable[[str], None]) -> None:
        system = {"Darwin": "mac", "Linux": "linux"}.get(platform.system())
        if system is None:
            raise RuntimeError("当前系统不支持自动安装 Neo4j，请安装 Docker 或用 mem db connect 连接已有的 Neo4j")
        arch = "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
        if not (self._java_home() / "bin" / "java").exists():
            log("  下载 Java 21 运行时 …")
            _download(f"https://api.adoptium.net/v3/binary/latest/21/ga/{system}/{arch}/jre/hotspot/normal/eclipse",
                      self.root / "jdk", log)
        if not (self.neo4j_home / "bin" / "neo4j").exists():
            for version in NEO4J_VERSIONS:
                log(f"  下载 Neo4j Community {version} …")
                try:
                    _download(f"https://dist.neo4j.org/neo4j-community-{version}-unix.tar.gz", self.neo4j_home, log)
                    break
                except httpx.HTTPStatusError:
                    continue
            else:
                raise RuntimeError("Neo4j 下载失败，请检查网络后重试 mem db install")
        conf_path = self.neo4j_home / "conf" / "neo4j.conf"
        settings = {**CONF, "server.bolt.listen_address": f":{port}"}
        lines = [line for line in conf_path.read_text(encoding="utf-8").splitlines()
                 if line.split("=", 1)[0].lstrip("#").strip() not in settings]
        conf_path.write_text("\n".join([*lines, *(f"{k}={v}" for k, v in settings.items())]) + "\n", encoding="utf-8")
        if not (self.neo4j_home / "data" / "databases" / "system").exists():
            subprocess.run([str(self.neo4j_home / "bin" / "neo4j-admin"), "dbms", "set-initial-password", password],
                           env=self._env(), check=True, capture_output=True)

    # ------------------------------------------------------------------ process control
    def start(self, log: Callable[[str], None] = lambda _: None, wait: float = 120) -> bool:
        cfg = self.config
        if not cfg or self.healthy():
            return self.healthy()
        if cfg.get("mode") == "native":
            subprocess.run([str(self.neo4j_home / "bin" / "neo4j"), "start"], env=self._env(), capture_output=True)
        elif cfg.get("mode") == "docker":
            if subprocess.run(["docker", "start", CONTAINER], capture_output=True).returncode:
                data = self.home / "neo4j-data"
                data.mkdir(parents=True, exist_ok=True)
                subprocess.run(["docker", "run", "-d", "--name", CONTAINER, "--restart", "unless-stopped",
                                "-p", f"127.0.0.1:{cfg['port']}:7687", "-v", f"{data}:/data",
                                "-e", f"NEO4J_AUTH=neo4j/{self.runtime.get_secret(SECRET)}",
                                "-e", "NEO4J_server_memory_heap_max__size=1g", "neo4j:5.26-community"], check=True,
                               capture_output=True)
        else:
            return False
        log("  等待 Neo4j 启动 …")
        deadline = time.time() + wait
        while time.time() < deadline:
            if self.healthy():
                return True
            time.sleep(2)
        return False

    def stop(self) -> None:
        mode = self.config.get("mode")
        if mode == "native":
            subprocess.run([str(self.neo4j_home / "bin" / "neo4j"), "stop"], env=self._env(), capture_output=True)
        elif mode == "docker":
            subprocess.run(["docker", "stop", CONTAINER], capture_output=True)

    def status(self) -> dict[str, Any]:
        cfg = self.config
        return {"configured": self.configured(), "mode": cfg.get("mode", ""), "uri": cfg.get("uri", ""),
                "database": self.database, "running": self.healthy()}

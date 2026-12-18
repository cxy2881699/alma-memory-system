from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from . import service
from .admin import rotate_local, token_path
from .backfill import pending as understanding_pending, understand_existing
from .cleanup import apply_meta, scan_meta
from .defaults import DEFAULTS, HUB_PORT
from .hub import MemoryHub, slug
from .integrations import DEFAULT_NAMES, DISPLAY, SUPPORTED, configure, detect
from .lifecycle import restore_backup
from .model_gateway import PRESETS, PROMPT_DIR
from .neo4jd import Neo4jRuntime
from .runtime import RuntimeStore

KIND_OF = {"claude": "claude", "codex": "codex", "cursor": "cursor", "openclaw": "openclaw", "dsh": "dsh"}
SETUP_MODELS = [
    ("ark", "火山引擎方舟（DeepSeek 抽取 + 豆包多模态向量，需要 API Key）"),
    ("deepseek", "DeepSeek（便宜、中文好，需要 API Key；不含向量模型）"),
    ("qwen", "通义千问（需要 API Key）"),
    ("openai", "OpenAI（需要 API Key）"),
    ("ollama", "Ollama 本机模型（免费，需要先安装并运行 Ollama）"),
    ("claude-cli", "借用 Claude Code 订阅（不需要 Key，会消耗订阅额度）"),
    ("codex-cli", "借用 Codex 订阅（不需要 Key，会消耗订阅额度）"),
    ("custom", "其他 OpenAI 兼容服务（自己填写地址和模型）"),
    ("none", "暂不配置（只保存对话原文，以后再配）"),
]


def emit(value: Any, as_json: bool = False) -> None:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    if as_json or isinstance(value, (dict, list)):
        print(json.dumps(value, ensure_ascii=False, indent=2, default=str))
    else:
        print(value)


def default_home() -> Path:
    return Path(os.environ.get("MEMHUB_HOME", "~/.agent-memory")).expanduser().resolve()


def configured_port(home: Path) -> int:
    from .runtime import RuntimeStore

    store = RuntimeStore(home / "runtime.db")
    try:
        url = str(store.get_config("hub_url", ""))
        return int(url.rsplit(":", 1)[1]) if url else HUB_PORT
    except (ValueError, TypeError):
        return HUB_PORT
    finally:
        store.close()


def set_hub_url(home: Path, port: int) -> None:
    from .runtime import RuntimeStore

    url = f"http://127.0.0.1:{port}"
    store = RuntimeStore(home / "runtime.db")
    try:
        store.set_config("hub_url", url)
    finally:
        store.close()
    agents = home / "agents"
    if agents.is_dir():
        for path in agents.glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            data["hub_url"] = url
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temporary, path)
            path.chmod(0o600)


def ask_secret(prompt: str, yes: bool = False) -> str:
    if yes:
        return ""
    try:
        return getpass.getpass(prompt + ": ").strip()
    except EOFError:
        return ""


def ask(prompt: str, default: str = "", yes: bool = False) -> str:
    if yes:
        return default
    try:
        value = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        return default
    return value or default


def confirm(prompt: str, yes: bool, default: bool = True) -> bool:
    if yes:
        return default
    answer = ask(prompt + (" [Y/n]" if default else " [y/N]"), "", False).lower()
    return default if not answer else answer in ("y", "yes", "是")


def health(port: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1.5) as response:
            return json.loads(response.read().decode())
    except Exception:
        return None


def call_api(path: str, method: str = "GET", payload: dict | None = None, port: int = HUB_PORT, timeout: float = 120) -> dict:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                     data=json.dumps(payload).encode() if payload is not None else None,
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def start_service(home: Path, port: int) -> dict:
    set_hub_url(home, port)
    existing = health(port)
    if existing and existing.get("service") == "agent-memory-hub":
        return {"status": "already_running", "url": f"http://127.0.0.1:{port}/admin"}
    if existing:
        raise RuntimeError(f"Port {port} is already used by another application")
    (home / "logs").mkdir(parents=True, exist_ok=True)
    log = open(home / "logs" / "hub.log", "a", encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "--factory", "memhub.app:build_app", "--host", "127.0.0.1", "--port", str(port)],
        env=dict(os.environ, MEMHUB_HOME=str(home)), stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
    )
    (home / "memhub.pid").write_text(str(process.pid))
    for _ in range(50):
        if health(port):
            return {"status": "running", "pid": process.pid, "url": f"http://127.0.0.1:{port}/admin"}
        time.sleep(0.2)
    return {"status": "failed", "log": str(home / "logs" / "hub.log")}


def stop_service(home: Path) -> dict:
    pid_path = home / "memhub.pid"
    if not pid_path.exists():
        return {"status": "not_running"}
    try:
        pid = int(pid_path.read_text())
        command = subprocess.run(["ps", "-p", str(pid), "-o", "command="], text=True, capture_output=True, timeout=3, check=False).stdout
        if "memhub.app" in command and "uvicorn" in command:
            os.kill(pid, signal.SIGTERM)
        elif command.strip():
            return {"status": "stale_pid", "message": "PID does not belong to Memory Hub; no process was terminated"}
    except (ProcessLookupError, ValueError, OSError, subprocess.TimeoutExpired):
        pass
    pid_path.unlink(missing_ok=True)
    return {"status": "stopped"}


def connect_agent(hub: MemoryHub, harness: str, name: str = "", backfill_days: float = 0, codex_home: str | None = None) -> dict:
    if harness == "generic":
        registration = hub.register_agent(name or "agent", "generic")
        return {"harness": "generic", "agent_id": registration["agent_id"], "config": registration["config_path"],
                "notes": ["按 docs/HOOK_PROTOCOL.md 调用 /v1/hook/recall 和 /v1/turns，凭据见上面的 config 文件。"]}
    if harness not in SUPPORTED:
        raise ValueError(f"不支持 {harness}，可选：{', '.join(SUPPORTED)}")
    agent_name = slug(name or DEFAULT_NAMES[harness])
    if harness == "openclaw":
        agent_name = "openclaw"  # the plugin reads agents/openclaw.json
    registration = hub.register_agent(agent_name, KIND_OF[harness])
    if harness == "codex" and codex_home:
        hub.set_agent_meta(registration["agent_id"], codex_home=str(Path(codex_home).expanduser()))
    result = configure(harness, agent_name, hub.home, hub.os_home, codex_home=codex_home)
    result["agent_id"] = registration["agent_id"]
    result["skipped_old_sessions"] = hub.mark_existing_transcripts(registration["agent_id"], backfill_days)
    return result


def configure_model_interactive(hub: MemoryHub, args) -> str:
    choice = args.model or ("none" if args.yes else "")
    if not choice:
        print("\n第 2 步：选择用来理解和整理记忆的模型")
        for i, (key, label) in enumerate(SETUP_MODELS, 1):
            hint = "（已检测到命令）" if key.endswith("-cli") and shutil.which(PRESETS[key]["command"][0]) else ""
            print(f"  {i}. {label}{hint}")
        raw = ask("请输入序号", "1", args.yes)
        choice = SETUP_MODELS[int(raw) - 1][0] if raw.isdigit() and 1 <= int(raw) <= len(SETUP_MODELS) else "deepseek"
    if choice == "none":
        return "未配置模型：对话原文照常保存，配置模型后会自动补处理。"
    if choice == "custom":
        url = args.base_url or ask("API 地址（例如 https://api.example.com/v1）", "", args.yes)
        model = args.model_name or ask("模型名称", "", args.yes)
        key = args.api_key or ask_secret("API Key（本地服务可留空）", args.yes)
        hub.configure_model_provider({"id": "custom", "name": "自定义", "api_type": "openai", "base_url": url, "model": model}, key,
                                     {"extract": {"provider_id": "custom", "model": ""}, "consolidate": {"provider_id": "custom", "model": ""}})
    else:
        spec = PRESETS[choice]
        key = args.api_key
        if spec["needs_key"] and not key:
            key = ask_secret(f"{spec['name']} 的 API Key", args.yes)
        try:
            hub.use_preset(choice, key, args.model_name or "", args.base_url or "")
        except ValueError as exc:
            return f"模型没有配置：{exc}。以后可以运行 mem model use {choice} --key <你的 Key>。"
    try:
        result = asyncio.run(hub.gateway.test_connection("extract"))
        return f"模型连接成功：{result['provider']} {result['model']}".strip()
    except Exception as exc:
        return f"模型已保存，但连接测试失败：{exc}。可以稍后运行 mem model test 重试。"


def cmd_setup(hub: MemoryHub, args) -> int:
    print("Alma 记忆系统 · 初始化向导（随时可以重新运行 mem setup）\n")
    name = args.device_name or ask("第 1 步：给这台设备起个名字，会出现在每条记忆的来源里", hub.device_name, args.yes)
    hub.set_device_name(name)
    hub.runtime.set_config("hub_url", f"http://127.0.0.1:{args.port}")
    print(f"  设备名称：{hub.device_name}")
    print("  " + configure_model_interactive(hub, args))

    found = [h for h in (args.agents.split(",") if args.agents else detect(hub.os_home)) if h in SUPPORTED]
    print("\n第 3 步：接入 Agent")
    if not found:
        print("  没有检测到 Claude Code / Codex / Cursor / OpenClaw / DeepSeek Harness，可以稍后运行 mem connect <名称>。")
    elif confirm("  检测到 " + "、".join(DISPLAY[h] for h in found) + "，全部接入？", args.yes):
        for harness in found:
            try:
                result = connect_agent(hub, harness, backfill_days=args.backfill_days)
                print(f"  ✓ {DISPLAY[harness]} → {result['agent_id']}")
                for note in result["notes"]:
                    print(f"    · {note}")
            except Exception as exc:
                print(f"  ✗ {DISPLAY[harness]}：{exc}")

    print("\n第 4 步：GitHub 记忆仓库（建议新建一个空的私有仓库，可留空以后再配）")
    remote = args.remote or ask("  仓库地址", hub.repository.remote_url(), args.yes)
    if remote and remote != hub.repository.remote_url():
        hub.repository.set_remote(remote)
        print("  已设置远端，服务启动后会自动拉取和每日推送。")

    if not args.no_start:
        print("\n第 5 步：本机记忆数据库 Neo4j（图 + 向量 + 全文检索；首次需下载约 300 MB）")
        try:
            hub.neo4j.install(log=print)
            print("  ✓ Neo4j 已运行")
        except Exception as exc:
            print(f"  ✗ Neo4j 没有装好：{exc}\n    记忆会先用临时本地索引，稍后运行 mem db install 重试。")
        print("\n第 6 步：启动服务")
        hub.close()
        if service.platform() != "none" and confirm("  开机自动启动 Memory Hub？（推荐，否则重启电脑后需要手动 mem start）", args.yes):
            result = service.install(hub.home, args.port)
            for _ in range(50):
                if health(args.port):
                    break
                time.sleep(0.2)
            print(f"  已设为开机自启：{result.get('status')} {result.get('detail', '')}".rstrip())
        else:
            result = start_service(hub.home, args.port)
            print(f"  {result.get('status')}：{result.get('url') or result.get('log')}")
    print("\n完成。重启已接入的 Agent 后，每轮对话都会自动带上相关记忆。")
    print("在 Agent 里问一句与之前项目有关的问题，即可验证；管理页：http://127.0.0.1:%d/admin" % args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mem", description="Alma 记忆系统：一份记忆，给你所有的 Agent")
    parser.add_argument("--home", default=str(default_home()))
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    setup = sub.add_parser("setup", help="初始化向导：设备名、模型、接入 Agent、GitHub 仓库、启动服务")
    setup.add_argument("--yes", "-y", action="store_true", help="不提问，全部使用参数或默认值")
    setup.add_argument("--device-name", default="")
    setup.add_argument("--model", choices=[k for k, _ in SETUP_MODELS], default="")
    setup.add_argument("--api-key", default="")
    setup.add_argument("--model-name", default="")
    setup.add_argument("--base-url", default="")
    setup.add_argument("--agents", default="", help="逗号分隔，例如 claude,cursor；默认自动检测")
    setup.add_argument("--remote", default="")
    setup.add_argument("--backfill-days", type=float, default=0)
    setup.add_argument("--port", type=int, default=HUB_PORT)
    setup.add_argument("--no-start", action="store_true")

    start = sub.add_parser("start")
    start.add_argument("--port", type=int, default=HUB_PORT)
    sub.add_parser("stop")
    svc = sub.add_parser("service", help="开机自启：install / uninstall / status")
    svc.add_argument("action", choices=["install", "uninstall", "status"])
    svc.add_argument("--port", type=int, default=HUB_PORT)
    projects = sub.add_parser("projects", help="查看项目，或把另一个文件夹归入已有项目")
    projects.add_argument("action", choices=["list", "attach"], nargs="?", default="list")
    projects.add_argument("project_id", nargs="?", default="")
    projects.add_argument("folder", nargs="?", default="")
    sub.add_parser("status")
    sub.add_parser("ui")
    doctor = sub.add_parser("doctor")
    doctor.add_argument("--cwd", default=os.getcwd(), help="同时检查这个目录的隐私与向量策略（默认当前目录）")
    sub.add_parser("selftest")
    init = sub.add_parser("init")
    init.add_argument("--remote", default="")

    connect = sub.add_parser("connect", help="接入一个 Agent：" + "、".join(SUPPORTED) + "，自己开发的用 generic")
    connect.add_argument("harness", choices=[*SUPPORTED, "generic"])
    connect.add_argument("--name", default="", help="同一 Harness 跑多个 Agent 时用来区分")
    connect.add_argument("--remove", action="store_true")
    connect.add_argument("--backfill-days", type=float, default=0, help="同时导入最近 N 天的历史会话")
    connect.add_argument("--codex-home", default=None)
    sub.add_parser("agents")

    remember = sub.add_parser("remember")
    remember.add_argument("content")
    remember.add_argument("--scope", choices=["project", "user"], default="user")
    remember.add_argument("--cwd", default=os.getcwd(), help="目录，用于识别项目和隐私标记；默认当前目录")
    remember.add_argument("--type", default="fact")
    remember.add_argument("--share", action="store_true",
                          help="在 local/off 目录里也写入可同步的记忆仓库（默认只写本机私有区）")
    recall = sub.add_parser("recall")
    recall.add_argument("query")
    recall.add_argument("--cwd", default=os.getcwd(), help="目录，用于识别项目和隐私标记；默认当前目录")
    recall.add_argument("--limit", type=int, default=10, help="最多返回的记忆条数")
    recall.add_argument("--gated", action="store_true", help="使用与在线 hook_recall 一致的门控、稀有度与 RRF 排序")
    recall.add_argument("--explain", action="store_true", help="输出在线门控、词项权重、各路得分与拦截原因诊断")
    show = sub.add_parser("show")
    show.add_argument("memory_id")
    correct = sub.add_parser("correct")
    correct.add_argument("memory_id")
    correct.add_argument("content")
    forget = sub.add_parser("forget", help="弃用一条记忆（不删除，历史保留，派生记忆会级联处理）")
    forget.add_argument("memory_id")
    forget.add_argument("--reason", default="用户弃用")
    forget_event = sub.add_parser("forget-event", help="弃用一段原始对话及由它得出的记忆")
    forget_event.add_argument("event_id")
    forget_event.add_argument("--reason", default="用户弃用这段对话")
    undo = sub.add_parser("undo")
    undo.add_argument("memory_id")

    sub.add_parser("recover-drafts", help="草稿库丢失后，从 Git 里尚未经过夜间理解的原始对话重新生成草稿")
    sub.add_parser("night", help="夜间理解：确认或取消今天白天的草稿（drafts enabled only）")
    for name in ("process", "consolidate", "sync", "pull", "push"):
        sub.add_parser(name)
    understand = sub.add_parser("understand", help="给写入时还没做理解的已有记忆补上推理、场景、领域和类别（会调用抽取模型）")
    understand.add_argument("--limit", type=int, default=0, help="最多处理多少条，0 为全部")
    understand.add_argument("--dry-run", action="store_true", help="只统计待处理的条数，不调用模型")
    rebuild = sub.add_parser("rebuild", help="从 Git 仓库重建 Neo4j；--vectors 只重新载入向量")
    rebuild.add_argument("--vectors", action="store_true")
    db = sub.add_parser("db", help="本机 Neo4j（图 + 向量 + 全文）：install / start / stop / status / connect")
    db.add_argument("action", choices=["install", "start", "stop", "status", "connect"])
    db.add_argument("--uri", default="", help="connect：已有 Neo4j 的地址，例如 bolt://127.0.0.1:7687")
    db.add_argument("--user", default="neo4j")
    db.add_argument("--password", default="")
    db.add_argument("--database", default="neo4j")
    admin_token = sub.add_parser("admin-token", help="远程管理令牌：rotate 生成新令牌并让旧令牌立即失效")
    admin_token.add_argument("action", choices=["rotate"])
    backup = sub.add_parser("backup")
    backup.add_argument("destination")
    restore = sub.add_parser("restore")
    restore.add_argument("backup")
    restore.add_argument("destination")

    model = sub.add_parser("model")
    model_sub = model.add_subparsers(dest="model_command", required=True)
    model_sub.add_parser("status")
    model_sub.add_parser("presets")
    use = model_sub.add_parser("use", help="使用预设：" + "、".join(PRESETS))
    use.add_argument("preset", choices=list(PRESETS))
    use.add_argument("--key", default="")
    use.add_argument("--model", default="")
    use.add_argument("--url", default="")
    custom = model_sub.add_parser("set", help="自定义 OpenAI 兼容服务")
    custom.add_argument("--url", required=True)
    custom.add_argument("--key", default="")
    custom.add_argument("--model", required=True)
    custom.add_argument("--name", default="custom")
    test = model_sub.add_parser("test", help="测试 extract / consolidate / rewrite_classify / rewrite_expand / embedding")
    test.add_argument("purpose", nargs="?", default="extract")
    test.add_argument("--fallback", action="store_true", help="测试兜底模型而不是主模型")
    fallback = model_sub.add_parser(
        "fallback", help="给 extract / consolidate 设置兜底模型：主模型超时、429 或不可用时才切换。"
                         "例如 mem model fallback extract --url https://api.deepseek.com/v1 --key sk-... --model deepseek-chat")
    fallback.add_argument("purpose", choices=["extract", "consolidate"])
    fallback.add_argument("--url", default="", help="兜底服务的 OpenAI 兼容地址；与 --provider 二选一")
    fallback.add_argument("--key", default="")
    fallback.add_argument("--model", default="")
    fallback.add_argument("--provider", default="", help="使用已配置的提供方 id")
    fallback.add_argument("--reasoning-effort", default="", choices=["", "minimal", "low", "medium", "high"])
    fallback.add_argument("--remove", action="store_true", help="删除这个用途的兜底模型")
    route = model_sub.add_parser("route", help="给某个用途指定已配置提供方的模型，例如 mem model route rewrite_expand ark qwen3-8b-20250429")
    route.add_argument("purpose")
    route.add_argument("provider")
    route.add_argument("model")
    route.add_argument("--reasoning-effort", default="", choices=["", "minimal", "low", "medium", "high"],
                       help="模型支持时的思考程度；minimal 为不思考，query 改写建议用 minimal")
    embedding = model_sub.add_parser("embedding", help="设置向量模型，例如 mem model embedding ark doubao-embedding-vision-251215")
    embedding.add_argument("provider")
    embedding.add_argument("model")

    prompts = sub.add_parser("prompts", help="把默认提示词复制到 <home>/prompts 供修改")
    prompts.add_argument("action", choices=["export", "path"])
    config = sub.add_parser("config", help="查看或修改默认设置，例如 mem config set recall.max_items 6")
    config.add_argument("action", choices=["show", "set", "reset"])
    config.add_argument("key", nargs="?", default="")
    config.add_argument("value", nargs="?", default="")
    cleanup = sub.add_parser("cleanup", help="清理：meta 列出关于记忆系统自身的记录，确认后用 --apply 弃用")
    cleanup.add_argument("target", choices=["meta"])
    cleanup.add_argument("--apply", default="", metavar="FILE", help="弃用确认过的清理文件里列出的记忆")
    uninstall = sub.add_parser("uninstall", help="移除所有已接入 Agent 的钩子；记忆数据保留")
    uninstall.add_argument("--yes", action="store_true")

    args = parser.parse_args(argv)
    home = Path(args.home).expanduser().resolve()

    try:
        if args.command == "start":
            set_hub_url(home, args.port)
            emit(service.start() if service.installed() else start_service(home, args.port), args.json)
            return 0
        if args.command == "stop":
            emit(service.stop() if service.installed() else stop_service(home), args.json)
            return 0
        if args.command == "service":
            if args.action == "install":
                stop_service(home)
                set_hub_url(home, args.port)
                emit(service.install(home, args.port), args.json)
            elif args.action == "uninstall":
                emit(service.uninstall(), args.json)
            else:
                emit({"platform": service.platform(), "installed": service.installed(), "running": bool(health(args.port))}, args.json)
            return 0
        if args.command == "ui":
            webbrowser.open(f"http://127.0.0.1:{configured_port(home)}/admin")
            return 0
        if args.command == "selftest":
            emit(call_api("/v1/selftest", "POST", {}, port=configured_port(home)), args.json)
            return 0
        if args.command == "restore":
            emit(restore_backup(args.backup, args.destination), args.json)
            return 0
        if args.command == "prompts":
            target = home / "prompts"
            if args.action == "export":
                target.mkdir(parents=True, exist_ok=True)
                for source in PROMPT_DIR.glob("*.md"):
                    if not (target / source.name).exists():
                        shutil.copy2(source, target / source.name)
                print(f"已复制到 {target}，修改后立即生效；删除文件即恢复默认。")
            else:
                print(target)
            return 0

        if args.command == "db" and args.action != "status":
            runtime = RuntimeStore(home / "runtime.db")
            neo4j = Neo4jRuntime(home, runtime)
            try:
                if args.action == "install":
                    result = neo4j.install(log=print)
                elif args.action == "connect":
                    result = neo4j.connect(args.uri, args.user, args.password or getpass.getpass("Neo4j 密码："), args.database)
                elif args.action == "start":
                    neo4j.start(print)
                    result = neo4j.status()
                else:
                    neo4j.stop()
                    result = neo4j.status()
            finally:
                runtime.close()
            if args.action in ("install", "connect") and health(configured_port(home)):
                result["next"] = "Memory Hub 正在运行，执行 mem stop && mem start 后改用 Neo4j"
            emit(result, args.json)
            return 0

        if args.command == "admin-token":
            port = configured_port(home)
            running = health(port)
            if running and running.get("service") == "agent-memory-hub":
                try:
                    result = call_api("/v1/admin-token/rotate", "POST", {}, port=port, timeout=10)
                except Exception as exc:
                    raise RuntimeError(
                        f"Hub 正在运行，但轮换接口不可用（{exc}）。请先重启 Hub 再重试，避免旧令牌继续有效。"
                    ) from exc
                token, applied = result["token"], "running"
            else:
                token, _ = rotate_local(home)
                applied = "next_start"
            payload = {"status": "rotated", "token": token, "path": str(token_path(home)), "applied": applied}
            if args.json:
                emit(payload, True)
            else:
                print(f"新的 admin token（只显示这一次）：{token}")
                print(f"已写入：{payload['path']}")
                if applied == "running":
                    print("旧 token 已立即失效。")
                else:
                    print("Hub 当前未运行；下次启动时生效。")
            return 0

        hub = MemoryHub(home)
        hub.initialize()
        try:
            return run_command(hub, args)
        finally:
            hub.close()
    except Exception as exc:
        emit({"status": "error", "error": str(exc)}, True)
        return 1


def run_command(hub: MemoryHub, args) -> int:
    command = args.command
    if command == "setup":
        return cmd_setup(hub, args)
    if command == "init":
        if args.remote:
            hub.repository.set_remote(args.remote)
        emit(hub.status(), args.json)
    elif command == "status":
        emit(hub.status(), args.json)
    elif command == "doctor":
        result = hub.diagnostics(getattr(args, "cwd", ""))
        if not health(configured_port(hub.home)):
            result["checks"].append({"name": "hub", "status": "warning", "message": "Memory Hub 没有运行，Agent 的对话会先暂存在本地。",
                                     "action": "运行 mem start；想开机自启请运行 mem service install。", "details": {}})
            result["status"] = "error" if result["status"] == "error" else "warning"
        emit(result, args.json)
    elif command == "projects":
        if args.action == "attach":
            if not args.project_id or not args.folder:
                raise ValueError("用法：mem projects attach <项目ID> <文件夹>")
            emit(hub.projects.merge_alias(args.project_id, args.folder), args.json)
        else:
            emit({"items": [p.model_dump(mode="json") for p in hub.repository.list_projects()]}, args.json)
    elif command == "agents":
        emit({"items": [a.model_dump(mode="json") for a in hub.repository.list_agents()]}, args.json)
    elif command == "connect":
        if args.remove and args.harness == "generic":
            agent_id = f"{slug(args.name or 'agent')}@{hub.device_name}"
            hub.disable_agent(agent_id)
            (hub.home / "agents" / f"{slug(args.name or 'agent')}.json").unlink(missing_ok=True)
            emit({"harness": "generic", "removed": True, "agent_id": agent_id}, args.json)
        elif args.remove:
            name = slug(args.name or DEFAULT_NAMES[args.harness])
            agent_id = f"{name}@{hub.device_name}"
            meta = (hub.runtime.get_config("agent_meta", {}) or {}).get(agent_id, {})
            result = configure(args.harness, name, hub.home, hub.os_home, remove=True, codex_home=args.codex_home or meta.get("codex_home"))
            hub.disable_agent(agent_id)
            (hub.home / "agents" / f"{name}.json").unlink(missing_ok=True)
            emit(result, args.json)
        else:
            emit(connect_agent(hub, args.harness, args.name, args.backfill_days, args.codex_home), args.json)
    elif command == "uninstall":
        if not args.yes:
            print("将移除所有已接入 Agent 的钩子，记忆仓库和本地数据保留。确认请加 --yes。")
            return 0
        for agent in hub.repository.list_agents():
            if agent.device_id == hub.device_id and agent.kind in SUPPORTED:
                meta = (hub.runtime.get_config("agent_meta", {}) or {}).get(agent.agent_id, {})
                emit(configure(agent.kind, agent.name, hub.home, hub.os_home, remove=True, codex_home=meta.get("codex_home")), args.json)
                hub.disable_agent(agent.agent_id)
        emit(service.uninstall() if service.installed() else stop_service(hub.home), args.json)
    elif command == "remember":
        result = hub.remember(hub.local_agent(), args.content, args.cwd, args.scope,
                              memory_type=args.type, share=args.share)
        if not args.json and not result.get("shared"):
            print(f"已写入本机私有区（{result.get('privacy')}）；如需同步到记忆仓库，请加 --share。", file=sys.stderr)
        emit(result, args.json)
    elif command == "recall":
        result = hub.recall(hub.local_agent(), args.query, args.cwd, limit=args.limit,
                            gated=args.gated, explain=args.explain)
        if args.json:
            emit(result, True)
        elif args.explain:
            exp = result.get("explain", {})
            lines = [
                f"空间: {', '.join(exp.get('spaces', []))} (project={exp.get('project') or '-'})",
                f"焦点: subpath={exp.get('focus', {}).get('subpath_terms', [])} "
                f"entities={exp.get('focus', {}).get('entities', [])} "
                f"categories={exp.get('focus', {}).get('categories', [])}",
                f"标记: {exp.get('flags', {})} | 向量就绪: {exp.get('vector_available')} | 阈值: {exp.get('thresholds', {})}",
                f"专有词(rare): {exp.get('query_keys', {}).get('rare', [])} | 未匹配权重: {exp.get('query_keys', {}).get('unmatched', 0.0)}",
                f"命中 ({len(result['items'])} 条):",
            ]
            for idx_i, item in enumerate(result["items"], 1):
                m = item["memory"]
                lines.append(
                    f"  {idx_i}. #{m['id']} [{m['type']}/{m['claim']}] score={item['score']} rel={item['relevance']} "
                    f"lex={item.get('lexical_coverage')} cos={item.get('cosine')} signals={item.get('signals')} "
                    f"reasons={item['reasons']} :: {m['content'][:72]}"
                )
            if exp.get("rejected"):
                lines.append(f"拦截/淘汰 ({len(exp['rejected'])} 条):")
                for rej in exp["rejected"][:10]:
                    lines.append(f"  - #{rej['id']} reason={rej['reason']} rel={rej.get('relevance')} "
                                 f"lex={rej.get('lexical_coverage')} cos={rej.get('cosine')} {rej.get('content', '')}")
            emit("\n".join(lines), False)
        else:
            emit(result["context"] or "没有找到相关记忆。", False)
    elif command == "show":
        emit(hub.memory_detail(args.memory_id) or {"status": "not_found"}, args.json)
    elif command == "correct":
        emit(hub.correct(args.memory_id, args.content), args.json)
    elif command == "forget":
        emit([r.model_dump(mode="json") for r in hub.deprecate(args.memory_id, reason=args.reason)], args.json)
    elif command == "forget-event":
        emit([r.model_dump(mode="json") for r in hub.deprecate_event(args.event_id, reason=args.reason)], args.json)
    elif command == "undo":
        emit(hub.undo(args.memory_id), args.json)
    elif command == "recover-drafts":
        emit(hub.recover_drafts(), args.json)
    elif command == "night":
        emit(asyncio.run(hub.nightly_understanding()), args.json)
    elif command == "process":
        emit({"processed": asyncio.run(hub.process_pending(100))}, args.json)
    elif command == "consolidate":
        emit(asyncio.run(hub.consolidate()), args.json)
    elif command == "understand":
        if args.dry_run:
            emit({"pending": len(understanding_pending(hub))}, args.json)
        else:
            emit(asyncio.run(understand_existing(hub, args.limit or None)), args.json)
    elif command in ("sync", "pull", "push"):
        emit(getattr(hub, command)(), args.json)
    elif command == "rebuild":
        emit({"generation": hub.rebuild(args.vectors)}, args.json)
    elif command == "db":
        emit(hub.db_status(), args.json)
    elif command == "backup":
        emit(hub.backup(args.destination), args.json)
    elif command == "cleanup":
        emit(apply_meta(hub, args.apply) if args.apply else scan_meta(hub), args.json)
    elif command == "model":
        if args.model_command == "status":
            emit(hub.model_status(), args.json)
        elif args.model_command == "presets":
            for key, spec in PRESETS.items():
                print(f"{key:12} {spec['name']}" + ("（需要 API Key）" if spec["needs_key"] else ""))
        elif args.model_command == "use":
            emit(hub.use_preset(args.preset, args.key, args.model, args.url), args.json)
        elif args.model_command == "set":
            emit(hub.configure_model_provider(
                {"id": args.name, "name": args.name, "api_type": "openai", "base_url": args.url, "model": args.model}, args.key,
                {"extract": {"provider_id": args.name, "model": ""}, "consolidate": {"provider_id": args.name, "model": ""}}), args.json)
        elif args.model_command == "embedding":
            emit(hub.use_embedding(args.provider, args.model), args.json)
        elif args.model_command == "route":
            emit(hub.route_model(args.purpose, args.provider, args.model, args.reasoning_effort), args.json)
        elif args.model_command == "fallback":
            if args.remove:
                emit(hub.set_fallback(args.purpose), args.json)
            else:
                provider_id = args.provider
                if args.url:
                    if not args.model:
                        raise SystemExit("使用 --url 时需要同时提供 --model")
                    provider_id = f"fallback-{args.purpose}"
                    hub.configure_model_provider({"id": provider_id, "name": f"兜底（{args.purpose}）", "api_type": "openai",
                                                  "base_url": args.url, "model": args.model}, args.key)
                if not provider_id:
                    raise SystemExit("需要 --url 或 --provider")
                emit(hub.set_fallback(args.purpose, provider_id, args.model, args.reasoning_effort), args.json)
        elif args.purpose == "embedding":
            emit(hub.test_embedding(), args.json)
        else:
            emit(asyncio.run(hub.gateway.test_connection(args.purpose, fallback=args.fallback)), args.json)
    elif command == "config":
        overrides = hub.runtime.get_config("settings", {}) or {}
        if args.action == "show":
            settings = hub.runtime.settings()
            settings["model_budget"] = hub.runtime.get_config("model_budget", {})
            emit(settings, True)
        elif args.action == "reset":
            hub.runtime.set_config("settings", {})
            print("已恢复默认设置。")
        else:
            section, _, key = args.key.partition(".")
            if section == "model_budget" and key in ("daily_calls", "daily_tokens"):
                try:
                    value = int(args.value)
                    if value < 0:
                        raise ValueError
                except ValueError:
                    raise ValueError(f"{args.key} 必须是非负整数")
                budget = hub.runtime.get_config("model_budget", {}) or {}
                budget[key] = value
                hub.runtime.set_config("model_budget", budget)
                print(f"{args.key} = {value}")
                return 0
            if section not in DEFAULTS or key not in DEFAULTS[section]:
                raise ValueError(f"未知设置：{args.key}，运行 mem config show 查看全部")
            try:
                value = json.loads(args.value)
            except ValueError:
                value = args.value
            overrides.setdefault(section, {})[key] = value
            hub.runtime.set_config("settings", overrides)
            print(f"{args.key} = {json.dumps(value, ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

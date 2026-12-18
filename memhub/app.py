from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .admin import ensure_token, token_path, write_token
from .cognitive import CognitiveError
from .hub import MemoryHub
from .model_gateway import ModelGatewayError
from .repository import RepositoryError, SyncConflict

AGENT_ROUTES = ("/v1/hook/", "/v1/turns", "/v1/remember", "/v1/recall", "/health")
# Local-only even when X-Admin-Token is presented: a leaked remote token must not be able to
# rotate itself and lock the real user out.
LOCAL_ONLY_ROUTES = ("/v1/admin-token/rotate",)
LOCAL_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}


class AgentRegistration(BaseModel):
    name: str
    kind: str = "generic"


class RecallHookRequest(BaseModel):
    session_id: str = ""
    prompt: str = ""
    cwd: str = ""
    mode: str = "inject"


class SessionRequest(BaseModel):
    session_id: str = ""
    cwd: str = ""


class CaptureRequest(BaseModel):
    session_id: str = ""
    transcript_path: str = ""
    cwd: str = ""
    last_assistant_message: str = ""
    # Generic, text-only agents (Trae, custom harnesses) have no transcript file. They can send
    # one or more turns directly; this is the same path as POST /v1/turns.
    turns: list[dict[str, Any]] = []
    user_text: str = ""
    assistant_text: str = ""
    text_content: str = ""
    native_turn_id: str = ""


class TurnsRequest(BaseModel):
    session_id: str
    cwd: str = ""
    turns: list[dict[str, Any]]


class RememberRequest(BaseModel):
    content: str = Field(min_length=1)
    cwd: str = ""
    scope: str = "project"
    type: str = "fact"
    session_id: str = "manual"
    share: bool = False


class RecallRequest(BaseModel):
    query: str
    cwd: str = ""
    limit: int = Field(default=10, ge=1, le=50)
    session_id: str = ""
    gated: bool = False
    explain: bool = False


class ProviderRequest(BaseModel):
    provider: dict[str, Any]
    api_key: str = ""
    purposes: dict[str, dict[str, str]] = {}


class PresetRequest(BaseModel):
    preset: str
    api_key: str = ""
    model: str = ""
    base_url: str = ""


class ModelTestRequest(BaseModel):
    purpose: str = "extract"
    fallback: bool = False


class FallbackRequest(BaseModel):
    purpose: str
    provider_id: str = ""
    model: str = ""
    reasoning_effort: str = ""


class CorrectionRequest(BaseModel):
    content: str
    base_revision: int | None = None


class ReasonRequest(BaseModel):
    reason: str = ""


class BackupRequest(BaseModel):
    destination: str


class RemoteRequest(BaseModel):
    url: str


class Neo4jConnectRequest(BaseModel):
    uri: str
    user: str = "neo4j"
    password: str
    database: str = "neo4j"


def create_app(home: str | Path | None = None, *, worker: bool = False) -> FastAPI:
    hub = MemoryHub(home or os.environ.get("MEMHUB_HOME", "~/.agent-memory"))

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        hub.initialize()
        # Hooks run in worker threads; query rewriting hands its model calls to this loop.
        hub.loop = asyncio.get_running_loop()
        stop = asyncio.Event()

        async def run_worker():
            ticks = 0
            while not stop.is_set():
                try:
                    await hub.process_pending()
                    if ticks % 60 == 0:
                        await hub.maintenance()
                    if ticks % 10 == 5:
                        await asyncio.to_thread(hub.embed_backfill)
                    if ticks % 45 == 20:
                        await asyncio.to_thread(hub.embedder.warm)
                    if ticks % 30 == 15 and hub.index.graph and not await asyncio.to_thread(hub.neo4j.healthy):
                        hub.runtime.audit("neo4j.restart", {})
                        await asyncio.to_thread(hub.neo4j.start)
                except Exception as exc:  # the worker must survive any single failure
                    hub.runtime.audit("worker.error", {"error": f"{type(exc).__name__}: {exc}"[:300]})
                ticks += 1
                await asyncio.sleep(1)

        task = asyncio.create_task(run_worker()) if worker else None
        try:
            yield
        finally:
            stop.set()
            hub.loop = None
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            await hub.gateway.aclose()
            hub.close()

    app = FastAPI(title="Alma Memory Hub", version=__version__, lifespan=lifespan)
    app.state.hub = hub

    admin_token = ensure_token(hub.home, hub.runtime)
    admin_token_file = token_path(hub.home)

    @app.middleware("http")
    async def revalidate_static(request: Request, call_next):
        # After an upgrade the console must load the new scripts, not a cached copy.
        response = await call_next(request)
        if request.url.path.startswith("/static/") or request.url.path in ("/", "/admin"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.middleware("http")
    async def protect_admin(request: Request, call_next):
        # Agent routes carry their own Bearer token. Admin routes need a local client *and* a local
        # Host header, so a web page using DNS rebinding cannot read memories or change the model URL.
        if request.url.path not in LOCAL_ONLY_ROUTES:
            presented = request.headers.get("X-Admin-Token", "")
            if request.url.path.startswith(AGENT_ROUTES) or secrets.compare_digest(presented, admin_token):
                return await call_next(request)
        client = request.client.host if request.client else ""
        host = request.headers.get("host", "")
        host = host[1:host.find("]")] if host.startswith("[") else host.rsplit(":", 1)[0]
        if client not in LOCAL_CLIENTS or host not in LOCAL_HOSTS:
            return JSONResponse({"detail": "Administration is only available from this machine (or with X-Admin-Token)"}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            fetch_site = request.headers.get("sec-fetch-site", "").lower()
            origin = request.headers.get("origin", "")
            if fetch_site in ("cross-site", "same-site"):
                return JSONResponse({"detail": "Cross-site administration is not allowed"}, status_code=403)
            if origin:
                from urllib.parse import urlsplit

                parsed = urlsplit(origin)
                if parsed.scheme not in ("http", "https") or parsed.netloc != request.headers.get("host", ""):
                    return JSONResponse({"detail": "Origin does not match the local administration host"}, status_code=403)
        return await call_next(request)

    def agent_id(authorization: str = Header(default="")) -> str:
        token = authorization.removeprefix("Bearer ").strip()
        try:
            return hub.authenticate(token).agent_id
        except (PermissionError, CognitiveError) as exc:
            raise HTTPException(401, str(exc)) from exc

    @app.exception_handler(CognitiveError)
    async def cognitive_error(_: Request, exc: CognitiveError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(ValueError)
    async def value_error(_: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(ModelGatewayError)
    async def model_error(_: Request, exc: ModelGatewayError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(PermissionError)
    async def permission_error(_: Request, exc: PermissionError):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(SyncConflict)
    async def sync_conflict(_: Request, exc: SyncConflict):
        return JSONResponse({"detail": str(exc), "state": "conflict"}, status_code=409)

    @app.exception_handler(RepositoryError)
    async def repository_error(_: Request, exc: RepositoryError):
        return JSONResponse({"detail": str(exc)}, status_code=500)

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "agent-memory-hub", "version": __version__, "device": hub.device_name}

    @app.post("/v1/admin-token/rotate")
    def rotate_admin_token():
        nonlocal admin_token
        admin_token = secrets.token_urlsafe(32)
        hub.runtime.set_secret("admin_token", admin_token)
        write_token(hub.home, admin_token)
        return {"rotated": True, "token": admin_token, "path": str(admin_token_file)}

    # ------------------------------------------------------------------ agent endpoints (Bearer token)
    @app.post("/v1/hook/recall")
    async def hook_recall(request: RecallHookRequest, http_request: Request, agent: str = Depends(agent_id)):
        result = await asyncio.to_thread(
            hub.hook_recall, agent, request.session_id, request.prompt, request.cwd, request.mode,
            commit_delivery=False,
        )
        plan = result.pop("_delivery", None)
        if plan is not None:
            if await http_request.is_disconnected():
                await asyncio.to_thread(hub.rollback_delivery, plan)
            else:
                await asyncio.to_thread(hub.commit_delivery, plan)
        return result

    @app.post("/v1/hook/mid")
    async def hook_mid(request: SessionRequest, http_request: Request, agent: str = Depends(agent_id)):
        result = await asyncio.to_thread(hub.hook_mid, agent, request.session_id, commit_delivery=False)
        plan = result.pop("_delivery", None)
        if plan is not None:
            if await http_request.is_disconnected():
                await asyncio.to_thread(hub.rollback_delivery, plan)
            else:
                await asyncio.to_thread(hub.commit_delivery, plan)
        return result

    @app.post("/v1/hook/start")
    def hook_start(request: SessionRequest, agent: str = Depends(agent_id)):
        return hub.hook_start(agent, request.session_id, request.cwd)

    @app.post("/v1/hook/capture")
    def hook_capture(request: CaptureRequest, http_request: Request, agent: str = Depends(agent_id)):
        if request.transcript_path:
            client = http_request.client.host if http_request.client else ""
            if client not in LOCAL_CLIENTS:
                raise HTTPException(403, "Transcript paths can only be submitted by an on-device agent; use /v1/turns for remote events")
            path = Path(request.transcript_path).expanduser().resolve()
            allowed = [(hub.os_home / name).resolve() for name in (".claude", ".codex", ".cursor", ".openclaw")]
            if not any(path.is_relative_to(root) for root in allowed):
                raise HTTPException(403, "Transcript path is outside the agent's approved transcript directories")
            return hub.capture_transcript(agent, request.transcript_path, request.session_id, request.cwd,
                                          request.last_assistant_message)
        if request.turns:
            return hub.capture_turns(agent, request.session_id, request.turns, request.cwd)
        # Text-only Stop hooks: no file to parse, but the turn is still a first-class event.
        user_text = request.user_text or ""
        assistant_text = request.assistant_text or request.last_assistant_message or request.text_content or ""
        if not user_text and not assistant_text:
            raise HTTPException(400, "capture requires transcript_path or turn text")
        turn_id = request.native_turn_id or hashlib.sha256(
            f"{request.session_id}\x1f{user_text}\x1f{assistant_text}".encode("utf-8")).hexdigest()[:16]
        turn = {"native_turn_id": turn_id, "user_text": user_text, "assistant_text": assistant_text}
        return hub.capture_turns(agent, request.session_id, [turn], request.cwd)

    @app.post("/v1/turns")
    def turns(request: TurnsRequest, agent: str = Depends(agent_id)):
        return hub.capture_turns(agent, request.session_id, request.turns, request.cwd)

    @app.post("/v1/remember")
    def remember(request: RememberRequest, agent: str = Depends(agent_id)):
        return hub.remember(agent, request.content, request.cwd, request.scope, request.session_id,
                            request.type, share=request.share)

    @app.post("/v1/recall")
    def recall(request: RecallRequest, agent: str = Depends(agent_id)):
        return hub.recall(agent, request.query, request.cwd, request.limit, request.session_id,
                          gated=request.gated, explain=request.explain)

    # ------------------------------------------------------------------ local administration
    @app.get("/v1/status")
    def status():
        return hub.status()

    @app.get("/v1/agents")
    def list_agents():
        return {"items": [a.model_dump(mode="json") for a in hub.repository.list_agents()]}

    @app.post("/v1/agents")
    def register_agent(request: AgentRegistration):
        result = hub.register_agent(request.name, request.kind)
        return {"agent": result["profile"].model_dump(mode="json"), "token": result["token"], "config_path": result["config_path"]}

    @app.get("/v1/projects")
    def list_projects():
        return {"items": [p.model_dump(mode="json") for p in hub.repository.list_projects()]}

    @app.get("/v1/memories")
    def memories(query: str = "", space: str = "", include_inactive: bool = True):
        return {"items": [m.model_dump(mode="json") for m in hub.list_memories(query, space, include_inactive)]}

    @app.get("/v1/memories/{memory_id}")
    def memory_detail(memory_id: str):
        detail = hub.memory_detail(memory_id)
        if detail is None:
            raise HTTPException(404, "Memory not found")
        return detail

    @app.post("/v1/memories/{memory_id}/correct")
    def correct(memory_id: str, request: CorrectionRequest):
        return hub.correct(memory_id, request.content, base_revision=request.base_revision).model_dump(mode="json")

    @app.post("/v1/memories/{memory_id}/deprecate")
    def deprecate(memory_id: str, request: ReasonRequest | None = None):
        revisions = hub.deprecate(memory_id, reason=(request.reason if request and request.reason else "用户弃用"))
        return {"items": [r.model_dump(mode="json") for r in revisions]}

    @app.post("/v1/memories/{memory_id}/deactivate")
    def deactivate(memory_id: str):
        return deprecate(memory_id, None)

    @app.post("/v1/memories/{memory_id}/undo")
    def undo(memory_id: str):
        return hub.undo(memory_id).model_dump(mode="json")

    @app.post("/v1/events/{event_id}/deprecate")
    def deprecate_event(event_id: str, request: ReasonRequest | None = None):
        revisions = hub.deprecate_event(event_id, reason=(request.reason if request and request.reason else "用户弃用这段对话"))
        return {"items": [r.model_dump(mode="json") for r in revisions]}

    @app.post("/v1/process")
    async def process(limit: int = 20):
        return {"processed": await hub.process_pending(limit)}

    @app.post("/v1/consolidate")
    async def consolidate():
        return await hub.consolidate()

    @app.post("/v1/sync")
    def sync():
        return hub.sync()

    @app.post("/v1/rebuild")
    def rebuild(vectors_only: bool = False):
        return {"generation": hub.rebuild(vectors_only)}

    @app.get("/v1/db")
    def db_status():
        return hub.db_status()

    @app.post("/v1/db/connect")
    def db_connect(request: Neo4jConnectRequest):
        try:
            hub.neo4j.connect(request.uri, request.user, request.password, request.database)
        except RuntimeError as exc:
            raise HTTPException(400, str(exc)) from exc
        return hub.reload_store()

    @app.post("/v1/db/start")
    def db_start():
        hub.neo4j.start()
        return hub.reload_store()

    @app.get("/v1/repository")
    def repository_status():
        return hub.status()["sync"]

    @app.post("/v1/repository/remote")
    def repository_remote(request: RemoteRequest):
        return hub.set_remote(request.url)

    @app.post("/v1/repository/test")
    def repository_test():
        return hub.repository.check_remote()

    @app.get("/v1/graph")
    def memory_graph(include_inactive: bool = False, limit: int = 800):
        return hub.memory_graph(include_inactive, min(limit, 2000))

    @app.get("/v1/activity/conversations")
    def activity_conversations(agent: str = "", limit: int = 50):
        return hub.recent_conversations(min(limit, 200), agent)

    @app.get("/v1/activity/extractions")
    def activity_extractions(limit: int = 30):
        return {"items": hub.recent_extractions(min(limit, 100))}

    @app.get("/v1/activity/recalls")
    def activity_recalls(limit: int = 50):
        return {"items": hub.recent_recalls(min(limit, 200))}

    @app.get("/v1/events/{event_id}")
    def event_detail(event_id: str):
        detail = hub.event_detail(event_id)
        if detail is None:
            raise HTTPException(404, "Event not found")
        return detail

    @app.get("/v1/jobs")
    def jobs():
        return {"items": hub.runtime.list_jobs()}

    @app.get("/v1/deliveries")
    def deliveries():
        return {"items": hub.runtime.recent_deliveries()}

    @app.get("/v1/model-calls")
    def model_calls():
        return {"items": hub.runtime.recent_model_calls()}

    @app.get("/v1/models")
    def models():
        return hub.model_status()

    @app.post("/v1/models/providers")
    def configure_provider(request: ProviderRequest):
        return hub.configure_model_provider(request.provider, request.api_key, request.purposes)

    @app.post("/v1/models/preset")
    def use_preset(request: PresetRequest):
        return hub.use_preset(request.preset, request.api_key, request.model, request.base_url)

    @app.post("/v1/models/test")
    async def test_model(request: ModelTestRequest):
        if request.purpose == "embedding":
            return await asyncio.to_thread(hub.test_embedding)
        return await hub.gateway.test_connection(request.purpose, fallback=request.fallback)

    @app.post("/v1/models/fallback")
    def set_fallback(request: FallbackRequest):
        return hub.set_fallback(request.purpose, request.provider_id, request.model, request.reasoning_effort)

    @app.post("/v1/backup")
    def backup(request: BackupRequest):
        return hub.backup(request.destination)

    @app.get("/v1/doctor")
    def doctor():
        return hub.diagnostics()

    @app.post("/v1/selftest")
    def selftest():
        # Runs in a throwaway Hub so the real repository is never touched.
        with tempfile.TemporaryDirectory(prefix="memhub-selftest-") as tmp:
            isolated = MemoryHub(Path(tmp) / "home", os_home=tmp)
            try:
                isolated.initialize()
                a = isolated.register_agent("selftest-a", "generic")["agent_id"]
                b = isolated.register_agent("selftest-b", "generic")["agent_id"]
                isolated.remember(a, "自检记忆 ZXQ 使用 Polar 支付", scope="user")
                shared = bool(isolated.recall(b, "ZXQ 支付")["items"])
                isolated.remember(a, "PRIVATEUNIQUETOKEN", space=f"agent/{a}/private")
                private_hidden = not isolated.recall(b, "PRIVATEUNIQUETOKEN")["items"]
                memory_id = isolated.recall(b, "ZXQ 支付")["items"][0]["memory"]["id"]
                isolated.deprecate(memory_id)
                deprecated_hidden = not isolated.recall(b, "ZXQ 支付")["items"]
                isolated.undo(memory_id)
                undo_restored = bool(isolated.recall(b, "ZXQ 支付")["items"])
                isolated.rebuild()
                survives_rebuild = bool(isolated.recall(b, "ZXQ 支付")["items"])
            finally:
                isolated.close()
        checks = {"shared_recall": shared, "private_isolation": private_hidden, "deprecate": deprecated_hidden,
                  "undo": undo_restored, "rebuild": survives_rebuild}
        return {"status": "ok" if all(checks.values()) else "failed", **checks, "production_repository_unchanged": True}

    static = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=static), name="static")

    @app.get("/", include_in_schema=False)
    @app.get("/admin", include_in_schema=False)
    def admin():
        # Versioned script URL: an upgraded console never runs a cached older admin.js.
        version = int(max(p.stat().st_mtime for p in static.glob("*.js")))
        html = (static / "admin.html").read_text(encoding="utf-8")
        return HTMLResponse(html.replace('src="/static/admin.js"', f'src="/static/admin.js?v={version}"'))

    return app


def build_app() -> FastAPI:
    """Factory for `uvicorn --factory memhub.app:build_app`."""
    return create_app(worker=os.environ.get("MEMHUB_WORKER", "1") != "0")

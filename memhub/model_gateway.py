"""Model access for extraction and consolidation.

Two provider kinds:
- "openai": any OpenAI-compatible HTTP API (DeepSeek, OpenAI, Ollama, vLLM, ...).
- "cli": borrow an installed agent's own model in headless mode (`claude -p`, `codex exec`),
  for users with a subscription but no API key. Child processes run with MEMHUB_DISABLE=1 so
  their own memory hooks do not capture the extraction prompt.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, TYPE_CHECKING
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator, model_validator

if TYPE_CHECKING:
    from .runtime import RuntimeStore

# rewrite_* never fall back to another purpose: when they are not configured, query rewriting is skipped.
CHAT_PURPOSES = frozenset({"extract", "consolidate", "rewrite_classify", "rewrite_expand"})
PURPOSES = CHAT_PURPOSES | {"embedding"}
PURPOSE_ALIASES = {"sleep": "consolidate", "deep": "consolidate"}
REASONING_EFFORTS = ("minimal", "low", "medium", "high")
REDACTED = "[REDACTED]"
PROMPT_DIR = Path(__file__).parent / "prompts"

# Ready-made providers so a beginner only needs to paste a key (or nothing, for CLI presets).
PRESETS: dict[str, dict[str, Any]] = {
    "ark": {"name": "火山引擎方舟", "api_type": "openai", "base_url": "https://ark.cn-beijing.volces.com/api/v3",
            "model": "deepseek-v4-1-flash-261017", "embedding_model": "doubao-embedding-vision-251215", "needs_key": True},
    "deepseek": {"name": "DeepSeek", "api_type": "openai", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "needs_key": True},
    "openai": {"name": "OpenAI", "api_type": "openai", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini",
               "embedding_model": "text-embedding-3-small", "needs_key": True},
    "qwen": {"name": "通义千问", "api_type": "openai", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus",
             "embedding_model": "text-embedding-v4", "needs_key": True},
    "ollama": {"name": "Ollama（本机）", "api_type": "openai", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b", "needs_key": False},
    "claude-cli": {"name": "Claude Code（借用订阅）", "api_type": "cli", "command": ["claude", "-p", "--output-format", "text"], "model": "", "needs_key": False},
    "codex-cli": {"name": "Codex（借用订阅）", "api_type": "cli", "command": ["codex", "exec", "--skip-git-repo-check", "-"], "model": "", "needs_key": False},
}


class ModelGatewayError(RuntimeError):
    """Base error that never includes model prompts or response bodies."""


class ModelGatewayConfigError(ModelGatewayError):
    pass


class ModelNotConfigured(ModelGatewayConfigError):
    pass


class ModelGatewayBudgetError(ModelGatewayError):
    pass


class ModelGatewayHTTPError(ModelGatewayError):
    """status is the provider's HTTP status, or None when no response came back (timeout, refused)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status

    @property
    def unavailable(self) -> bool:
        """The provider timed out, was unreachable, rate limited or failing: worth trying the fallback."""
        return self.status is None or self.status == 429 or self.status >= 500


class ModelGatewayResponseError(ModelGatewayError):
    pass


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: str = Field(min_length=1)
    name: str = ""
    base_url: str = ""
    model: str = ""
    api_type: Literal["openai", "cli"] = "openai"
    command: list[str] = Field(default_factory=list)
    secret_ref: str = ""

    @field_validator("api_type", mode="before")
    @classmethod
    def normalize_api_type(cls, value: Any) -> Any:
        return "openai" if value in {"openai_compatible", "openai-compatible"} else value

    @model_validator(mode="after")
    def validate_endpoint(self) -> "ProviderConfig":
        self.name = self.name or self.id
        if self.api_type == "cli":
            if not self.command:
                raise ValueError("a CLI provider requires command")
            return self
        if not self.model:
            raise ValueError("an OpenAI-compatible provider requires model")
        parsed = urlsplit(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("base_url cannot contain credentials, a query, or a fragment")
        self.base_url = self.base_url.rstrip("/")
        return self


class RouteConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    provider_id: str = Field(min_length=1)
    model: str = ""
    # Sent as-is to providers that support it (e.g. Ark: minimal / low / medium / high; minimal = no thinking).
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None


class PurposeConfig(RouteConfig):
    # Optional second provider, used only while the main one times out, rate limits or is down,
    # so memories keep being understood. Its own URL, key and model come from that provider.
    fallback: RouteConfig | None = None


class BudgetConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    daily_calls: int | None = Field(default=None, ge=0)
    daily_tokens: int | None = Field(default=None, ge=0)


@dataclass(frozen=True)
class _Route:
    provider: ProviderConfig
    model: str
    reasoning_effort: str | None = None
    fallback: "_Route | None" = None

    @property
    def version(self) -> str:
        return f"{self.provider.id}/{self.model}" if self.model else self.provider.id


@dataclass(frozen=True)
class _Reservation:
    date: str
    estimated_tokens: int


_PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----.*?-----END (?:[A-Z0-9]+ )?PRIVATE KEY-----", re.DOTALL)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_TOKEN_RE = re.compile(
    r"\b(?:"
    r"(?:sk|rk|pk)-(?:proj-|ant-)?[A-Za-z0-9_-]{12,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    # Agent tokens are "mem_" + 32 url-safe characters; memory ids ("mem_" + 20 hex) must stay readable.
    r"|mem_[A-Za-z0-9_-]{24,}"
    r")\b"
)
_SECRET_FIELD = (
    r"(?:api[_-]?key|access[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
    r"authorization|secret(?:[_-]?key|[_-]?access[_-]?key)?|client[_-]?secret|"
    r"password|passwd|token|private[_-]?key|credentials?)"
)
_ASSIGNMENT_RE = re.compile(
    r"(?ix)(?P<prefix>(?<![a-z0-9_])[\"']?(?:[a-z0-9]+[_-])*" + _SECRET_FIELD +
    r"[\"']?\s*[:=]\s*)(?:\"(?P<double>[^\"\r\n]+)\"|'(?P<single>[^'\r\n]+)'|(?P<bare>[^\s\"',;}{]+))"
)
_SECRET_KEY_MARKERS = frozenset({
    "apikey", "accesskey", "accesstoken", "refreshtoken", "authtoken", "authorization",
    "secret", "secretkey", "secretaccesskey", "clientsecret", "password", "passwd", "token",
    "privatekey", "credential", "credentials",
})


def _redact_assignment(match: re.Match[str]) -> str:
    if match.group("double") is not None:
        value = f'"{REDACTED}"'
    elif match.group("single") is not None:
        value = f"'{REDACTED}'"
    else:
        value = REDACTED
    return match.group("prefix") + value


def _secret_key(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", key.lower())
    return any(normalized == marker or normalized.endswith(marker) for marker in _SECRET_KEY_MARKERS)


def redact_text(value: str) -> str:
    value = _PRIVATE_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", value)
    value = _BEARER_RE.sub("Bearer [REDACTED]", value)
    value = _TOKEN_RE.sub(REDACTED, value)
    return _ASSIGNMENT_RE.sub(_redact_assignment, value)


def redact_data(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, (list, tuple)):
        return [redact_data(item) for item in value]
    if isinstance(value, dict):
        return {str(k): REDACTED if _secret_key(str(k)) else redact_data(v) for k, v in value.items()}
    return value


def _usage_counts(data: dict[str, Any]) -> tuple[int, int]:
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return 0, 0

    def count(name: str) -> int:
        value = usage.get(name, 0)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    return count("prompt_tokens"), count("completion_tokens")


def decode_json_content(content: Any) -> Any:
    if not isinstance(content, str) or not content.strip():
        raise ModelGatewayResponseError("model returned no JSON content")
    text = content.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1)
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        pass
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass
    raise ModelGatewayResponseError("model returned invalid JSON")


def load_prompt(name: str, home: Path | None = None) -> str:
    """User copies in <home>/prompts/<name>.md take precedence over the shipped defaults."""
    if home is not None:
        custom = home / "prompts" / f"{name}.md"
        if custom.is_file():
            return custom.read_text(encoding="utf-8")
    return (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")


def normalize_purpose(purpose: str) -> str:
    return PURPOSE_ALIASES.get(purpose, purpose)


async def _kill_and_reap(process: asyncio.subprocess.Process) -> None:
    """Kill the whole CLI process group and drain its pipes so no child is left running."""
    if process.returncode is None:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass
        except OSError:
            try:
                process.kill()
            except (ProcessLookupError, OSError):
                pass
    # communicate() both drains any remaining pipe data and waits for the child to be reaped.
    await process.communicate()


def _local(provider: ProviderConfig) -> bool:
    if provider.api_type != "openai":
        return False
    parsed = urlsplit(provider.base_url)
    return (parsed.scheme in {"http", "https"} and not parsed.username and not parsed.password
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"})


# After this many unavailable answers in a row the main provider is skipped for a while, so a long
# outage does not cost every request a timeout before the fallback is tried.
FAILOVER_AFTER = 3
FAILOVER_COOLDOWN_S = 600.0


def _without_temperature(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k != "temperature"}


def _rejects_temperature(response: httpx.Response) -> bool:
    """Some models (e.g. kimi-k3 on Ark) only accept their default temperature and answer 400 otherwise."""
    return response.status_code == 400 and "temperature" in response.text.lower()


class ModelGateway:
    def __init__(self, store: RuntimeStore, *, client: httpx.AsyncClient | None = None, timeout: float = 120.0,
                 cli_timeout: float = 300.0) -> None:
        self.store = store
        self._client = client
        self._owns_client = client is None
        self._timeout = timeout
        self._cli_timeout = cli_timeout
        self._budget_lock = asyncio.Lock()
        # (provider id, model) pairs that only accept their default temperature, learned from a 400.
        self._fixed_temperature: frozenset[tuple[str, str]] = frozenset()
        # provider id -> (unavailable answers in a row, skipped until this monotonic time)
        self._outages: dict[str, tuple[int, float]] = {}

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    def _get_client(self) -> httpx.AsyncClient:
        # An AsyncClient is bound to the loop it was first used on; CLI commands may run several loops.
        loop = asyncio.get_running_loop()
        if self._client is None or (self._owns_client and getattr(self, "_client_loop", None) is not loop):
            if self._owns_client or self._client is None:
                self._client = httpx.AsyncClient(timeout=self._timeout)
                self._owns_client = True
            self._client_loop = loop
        return self._client

    # ------------------------------------------------------------------ configuration
    def _providers(self) -> dict[str, ProviderConfig]:
        raw = self.store.get_config("model_providers", []) or []
        try:
            providers = TypeAdapter(list[ProviderConfig]).validate_python(raw)
        except ValidationError as exc:
            raise ModelGatewayConfigError("model_providers is invalid") from exc
        result: dict[str, ProviderConfig] = {}
        for provider in providers:
            if provider.id in result:
                raise ModelGatewayConfigError("provider ids must be unique")
            result[provider.id] = provider
        return result

    def _purposes(self) -> dict[str, Any]:
        raw = self.store.get_config("model_purposes", {}) or {}
        if not isinstance(raw, dict):
            raise ModelGatewayConfigError("model_purposes must be an object")
        return {normalize_purpose(k): v for k, v in raw.items()}

    def configured(self, purpose: str) -> bool:
        try:
            self._route(purpose)
            return True
        except ModelGatewayError:
            return False

    def _route(self, purpose: str) -> _Route:
        purpose = normalize_purpose(purpose)
        if purpose not in PURPOSES:
            raise ModelGatewayConfigError(f"unknown model purpose: {purpose}")
        purposes = self._purposes()
        if purpose not in purposes and purpose == "consolidate" and "extract" in purposes:
            purposes[purpose] = purposes["extract"]
        if purpose not in purposes:
            raise ModelNotConfigured(f"no model configured for '{purpose}'")
        try:
            selected = PurposeConfig.model_validate(purposes[purpose])
        except ValidationError as exc:
            raise ModelGatewayConfigError(f"model_purposes.{purpose} is invalid") from exc
        providers = self._providers()
        provider = providers.get(selected.provider_id)
        if provider is None:
            raise ModelGatewayConfigError(f"unknown provider for purpose '{purpose}'")
        fallback = None
        if selected.fallback is not None:
            backup = providers.get(selected.fallback.provider_id)
            if backup is None:
                raise ModelGatewayConfigError(f"unknown fallback provider for purpose '{purpose}'")
            fallback = _Route(backup, selected.fallback.model or backup.model, selected.fallback.reasoning_effort)
        return _Route(provider, selected.model or provider.model, selected.reasoning_effort, fallback)

    def is_local(self, purpose: str) -> bool:
        """True when the purpose's endpoint is on this machine, so private text never leaves it."""
        try:
            return _local(self._route(purpose).provider)
        except ModelGatewayError:
            return False

    def active_model_version(self, purpose: str) -> str:
        return self._route(purpose).version

    # ------------------------------------------------------------------ budget
    def _today(self) -> str:
        return datetime.now(timezone.utc).date().isoformat()

    def _budget(self) -> BudgetConfig:
        try:
            return BudgetConfig.model_validate(self.store.get_config("model_budget", {}) or {})
        except ValidationError as exc:
            raise ModelGatewayConfigError("model_budget is invalid") from exc

    def _usage(self, date: str) -> dict[str, Any]:
        value = self.store.get_config("model_usage", {}) or {}
        if not isinstance(value, dict) or value.get("date") != date:
            return {"date": date, "calls": 0, "tokens": 0}
        calls, tokens = value.get("calls", 0), value.get("tokens", 0)
        return {"date": date, "calls": calls if isinstance(calls, int) and calls >= 0 else 0,
                "tokens": tokens if isinstance(tokens, int) and tokens >= 0 else 0}

    async def _reserve(self, estimated_tokens: int) -> _Reservation:
        budget, date = self._budget(), self._today()
        async with self._budget_lock:
            usage = self._usage(date)
            if budget.daily_calls is not None and usage["calls"] + 1 > budget.daily_calls:
                raise ModelGatewayBudgetError("daily model call budget exceeded")
            if budget.daily_tokens is not None and usage["tokens"] + estimated_tokens > budget.daily_tokens:
                raise ModelGatewayBudgetError("daily model token budget exceeded")
            usage["calls"] += 1
            usage["tokens"] += estimated_tokens
            self.store.set_config("model_usage", usage)
        return _Reservation(date, estimated_tokens)

    async def _settle(self, reservation: _Reservation, actual_tokens: int) -> None:
        async with self._budget_lock:
            usage = self._usage(reservation.date)
            usage["tokens"] = max(0, usage["tokens"] - reservation.estimated_tokens + actual_tokens)
            self.store.set_config("model_usage", usage)

    # ------------------------------------------------------------------ transports
    async def _post(self, purpose: str, route: _Route, path: str, body: dict[str, Any]) -> dict[str, Any]:
        provider = route.provider
        api_key = self.store.get_secret(provider.secret_ref) if provider.secret_ref else ""
        if provider.secret_ref and not api_key:
            raise ModelGatewayConfigError(f"secret '{provider.secret_ref}' is not configured")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        safe_body = redact_data(body)
        estimated = max(1, (len(json.dumps(safe_body, ensure_ascii=False, default=str)) + 3) // 4)
        reservation = await self._reserve(estimated)
        started = time.perf_counter()
        key = (provider.id, route.model)
        if key in self._fixed_temperature:
            safe_body = _without_temperature(safe_body)
        try:
            response = await self._get_client().post(f"{provider.base_url}{path}", headers=headers, json=safe_body)
            if "temperature" in safe_body and _rejects_temperature(response):
                self._fixed_temperature = self._fixed_temperature | {key}
                safe_body = _without_temperature(safe_body)
                response = await self._get_client().post(f"{provider.base_url}{path}", headers=headers, json=safe_body)
            if response.is_error:
                raise ModelGatewayHTTPError(f"provider '{provider.id}' returned HTTP {response.status_code}",
                                            response.status_code)
            data = response.json()
            if not isinstance(data, dict):
                raise ModelGatewayResponseError("provider returned a non-object response")
        except Exception as exc:
            await self._settle(reservation, 0)
            error = str(exc) if isinstance(exc, ModelGatewayError) else type(exc).__name__
            self.store.log_model_call(purpose, provider.id, route.model, False, (time.perf_counter() - started) * 1000, error=error[:300])
            if isinstance(exc, ModelGatewayError):
                raise
            raise ModelGatewayHTTPError(f"provider '{provider.id}' request failed ({type(exc).__name__})") from exc
        input_tokens, output_tokens = _usage_counts(data)
        await self._settle(reservation, input_tokens + output_tokens if isinstance(data.get("usage"), dict) else estimated)
        self.store.log_model_call(purpose, provider.id, route.model, True, (time.perf_counter() - started) * 1000, input_tokens, output_tokens)
        return data

    async def _run_cli(self, purpose: str, route: _Route, prompt: str) -> str:
        provider = route.provider
        command = list(provider.command)
        if not shutil.which(command[0]):
            raise ModelGatewayConfigError(f"command '{command[0]}' was not found on PATH")
        if route.model and command[0] == "claude":
            command += ["--model", route.model]
        if route.model and command[0] == "codex":
            command[2:2] = ["-m", route.model]
        estimated = max(1, (len(prompt) + 3) // 4)
        reservation = await self._reserve(estimated)
        env = dict(os.environ, MEMHUB_DISABLE="1")
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="memhub-model-") as workdir:
            try:
                process = await asyncio.create_subprocess_exec(
                    *command, cwd=workdir, env=env,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    start_new_session=os.name == "posix",
                )
                try:
                    stdout, _ = await asyncio.wait_for(
                        process.communicate(prompt.encode("utf-8")), timeout=self._cli_timeout,
                    )
                except BaseException:
                    # wait_for cancels communicate() on timeout; explicitly kill and reap the CLI.
                    await _kill_and_reap(process)
                    raise
                if process.returncode:
                    raise ModelGatewayHTTPError(f"provider '{provider.id}' exited with status {process.returncode}")
            except Exception as exc:
                await self._settle(reservation, 0)
                error = str(exc) if isinstance(exc, ModelGatewayError) else type(exc).__name__
                self.store.log_model_call(purpose, provider.id, route.model, False, (time.perf_counter() - started) * 1000, error=error[:300])
                if isinstance(exc, ModelGatewayError):
                    raise
                raise ModelGatewayHTTPError(f"provider '{provider.id}' failed ({type(exc).__name__})") from exc
        text = stdout.decode("utf-8", "replace")
        await self._settle(reservation, estimated + len(text) // 4)
        self.store.log_model_call(purpose, provider.id, route.model, True, (time.perf_counter() - started) * 1000, estimated, len(text) // 4)
        return text

    # ------------------------------------------------------------------ public API
    async def test_connection(self, purpose: str, fallback: bool = False) -> dict[str, Any]:
        purpose = normalize_purpose(purpose)
        route = self._route(purpose)
        if fallback:
            if route.fallback is None:
                raise ModelNotConfigured(f"no fallback model configured for '{purpose}'")
            route = route.fallback
        if route.provider.api_type == "cli":
            await self._run_cli(purpose, route, "Reply with the single word OK.")
        else:
            await self._post(purpose, route, "/chat/completions", {
                "model": route.model, "messages": [{"role": "user", "content": "Respond with OK."}],
                "temperature": 0, "max_tokens": 4,
            })
        return {"ok": True, "mode": route.provider.api_type, "purpose": purpose, "provider": route.provider.id, "model": route.model}

    def _usable_fallback(self, route: _Route) -> _Route | None:
        """The fallback, unless it would send text off this machine that the main route keeps on it."""
        backup = route.fallback
        if backup is None or (_local(route.provider) and not _local(backup.provider)):
            return None
        return backup

    def _skipping(self, provider_id: str) -> bool:
        failures, until = self._outages.get(provider_id, (0, 0.0))
        return failures >= FAILOVER_AFTER and time.monotonic() < until

    def _note(self, provider_id: str, ok: bool) -> None:
        if ok:
            self._outages.pop(provider_id, None)
            return
        failures = self._outages.get(provider_id, (0, 0.0))[0] + 1
        self._outages[provider_id] = (failures, time.monotonic() + FAILOVER_COOLDOWN_S if failures >= FAILOVER_AFTER else 0.0)

    async def generate_json(self, purpose: str, system: str, payload: Any) -> Any:
        purpose = normalize_purpose(purpose)
        if purpose not in CHAT_PURPOSES:
            raise ModelGatewayConfigError("generate_json requires a chat purpose")
        route = self._route(purpose)
        backup = self._usable_fallback(route)
        if backup is None:
            return await self._generate(purpose, route, system, payload)
        skipped = self._skipping(route.provider.id)
        if not skipped:
            try:
                result = await self._generate(purpose, route, system, payload)
                self._note(route.provider.id, True)
                return result
            except ModelGatewayHTTPError as exc:
                if not exc.unavailable:
                    raise
                self._note(route.provider.id, False)
                reason = str(exc)
        else:
            reason = "main provider skipped after repeated failures"
        self.store.audit("model.failover", {"purpose": purpose, "from": route.version, "to": backup.version,
                                            "reason": reason[:200]})
        return await self._generate(purpose, backup, system, payload)

    async def _generate(self, purpose: str, route: _Route, system: str, payload: Any) -> Any:
        user = json.dumps(redact_data(payload), ensure_ascii=False, default=str)
        if route.provider.api_type == "cli":
            prompt = redact_text(system) + "\n\n# 输入\n\n" + user + "\n\n只输出一个 JSON 对象，不要任何解释。"
            return decode_json_content(await self._run_cli(purpose, route, prompt))
        data = await self._post(purpose, route, "/chat/completions", {
            "model": route.model,
            "messages": [{"role": "system", "content": redact_text(system)}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
            "temperature": 0,
            **({"reasoning_effort": route.reasoning_effort} if route.reasoning_effort else {}),
        })
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelGatewayResponseError("provider response has no chat completion content") from exc
        return decode_json_content(content)

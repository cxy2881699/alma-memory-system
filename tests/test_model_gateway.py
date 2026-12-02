from __future__ import annotations

import json
import sys

import httpx
import pytest

from memhub.model_gateway import (
    ModelGateway,
    ModelGatewayBudgetError,
    ModelGatewayConfigError,
    ModelGatewayHTTPError,
    ModelGatewayResponseError,
    ModelNotConfigured,
    decode_json_content,
    load_prompt,
)
from memhub.runtime import RuntimeStore


@pytest.fixture
def store(tmp_path):
    runtime = RuntimeStore(tmp_path / "runtime.db")
    yield runtime
    runtime.close()


def configure_remote(store: RuntimeStore, *, purpose: str = "extract") -> None:
    store.set_secret("openai_key", "sk-test-secret-key-123456789")
    store.set_config("model_providers", [{
        "id": "main", "name": "Mock provider", "base_url": "https://models.example/v1/", "model": "chat-default",
        "api_type": "openai", "secret_ref": "openai_key",
    }])
    store.set_config("model_purposes", {purpose: {"provider_id": "main", "model": "chat-override"}})


def mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def chat_response(content, *, input_tokens: int = 7, output_tokens: int = 5) -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": input_tokens, "completion_tokens": output_tokens},
    })


@pytest.mark.asyncio
async def test_unconfigured_model_is_reported_not_faked(store):
    gateway = ModelGateway(store)
    assert gateway.configured("extract") is False
    with pytest.raises(ModelNotConfigured):
        await gateway.generate_json("extract", "system", {})
    with pytest.raises(ModelGatewayConfigError):
        await gateway.generate_json("embedding", "system", {})


def test_consolidation_falls_back_to_the_extraction_model(store):
    configure_remote(store, purpose="extract")
    gateway = ModelGateway(store)
    assert gateway.configured("consolidate")
    assert gateway.active_model_version("sleep") == "main/chat-override"  # old purpose name still accepted


@pytest.mark.asyncio
async def test_generate_json_uses_override_and_redacts_remote_content(store):
    configure_remote(store, purpose="consolidate")
    private_key = "-----BEGIN RSA PRIVATE KEY-----\nsecret-private-material\n-----END RSA PRIVATE KEY-----"
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return chat_response("```json\n{\"ok\": true}\n```")

    async with mock_client(handler) as client:
        result = await ModelGateway(store, client=client).generate_json(
            "consolidate", "Never expose this sk-live-123456789012345678",
            {"api_key": "sk-payload-123456789012345678", "key": private_key, "ordinary": "keep"},
        )
    assert result == {"ok": True}
    request = requests[0]
    assert request.url == "https://models.example/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer sk-test-secret-key-123456789"
    assert json.loads(request.content)["model"] == "chat-override"
    serialized = request.content.decode()
    for leaked in ("sk-live-123456789012345678", "sk-payload-123456789012345678", "secret-private-material"):
        assert leaked not in serialized
    assert "keep" in serialized
    call = store.recent_model_calls()[0]
    assert call["ok"] == 1 and call["input_tokens"] == 7 and call["output_tokens"] == 5


@pytest.mark.asyncio
async def test_cli_provider_borrows_an_agent_and_disables_its_hooks(store):
    script = "import os,sys,json; sys.stdin.read(); print('思考中…'); print(json.dumps({'disabled': os.environ.get('MEMHUB_DISABLE')}))"
    store.set_config("model_providers", [{"id": "cli", "api_type": "cli", "command": [sys.executable, "-c", script]}])
    store.set_config("model_purposes", {"extract": {"provider_id": "cli"}})
    result = await ModelGateway(store).generate_json("extract", "system", {"TURN": "x"})
    assert result == {"disabled": "1"}
    assert store.recent_model_calls()[0]["provider"] == "cli"


@pytest.mark.asyncio
async def test_missing_cli_command_is_a_config_error(store):
    store.set_config("model_providers", [{"id": "cli", "api_type": "cli", "command": ["definitely-not-installed-xyz"]}])
    store.set_config("model_purposes", {"extract": {"provider_id": "cli"}})
    with pytest.raises(ModelGatewayConfigError, match="not found"):
        await ModelGateway(store).generate_json("extract", "system", {})


def test_json_is_found_inside_chatty_output():
    assert decode_json_content("好的，结果如下：\n{\"memories\": []}\n希望有帮助") == {"memories": []}
    with pytest.raises(ModelGatewayResponseError):
        decode_json_content("no json here")


def test_user_prompt_overrides_take_precedence(tmp_path):
    assert "理解" in load_prompt("extract")
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "extract.md").write_text("my prompt", encoding="utf-8")
    assert load_prompt("extract", tmp_path) == "my prompt"
    assert "睡眠整理" in load_prompt("consolidate", tmp_path)


@pytest.mark.asyncio
async def test_daily_call_and_token_budgets_are_persistent(store):
    configure_remote(store)
    store.set_config("model_budget", {"daily_calls": 1, "daily_tokens": 1000})
    async with mock_client(lambda request: chat_response("{}", input_tokens=11, output_tokens=13)) as client:
        gateway = ModelGateway(store, client=client)
        assert await gateway.generate_json("extract", "system", {}) == {}
        assert store.get_config("model_usage")["tokens"] == 24
        with pytest.raises(ModelGatewayBudgetError):
            await gateway.generate_json("extract", "system", {})


@pytest.mark.asyncio
async def test_failed_http_call_is_logged_without_response_or_event_content(store):
    configure_remote(store)
    secret, event_text = "sk-response-123456789012345678", "full private event contents"
    async with mock_client(lambda request: httpx.Response(401, json={"error": f"bad key {secret}; {event_text}"})) as client:
        with pytest.raises(ModelGatewayHTTPError, match="HTTP 401"):
            await ModelGateway(store, client=client).generate_json("extract", event_text, {"secret": secret})
    call = store.recent_model_calls()[0]
    assert call["ok"] == 0 and call["error"] == "provider 'main' returned HTTP 401"


@pytest.mark.asyncio
async def test_remote_test_connection(store):
    configure_remote(store)
    async with mock_client(lambda request: chat_response("OK")) as client:
        result = await ModelGateway(store, client=client).test_connection("extract")
    assert result["ok"] is True and result["mode"] == "openai" and result["model"] == "chat-override"


def test_rewrite_purposes_never_fall_back_to_extraction(store):
    configure_remote(store, purpose="extract")
    gateway = ModelGateway(store)
    assert not gateway.configured("rewrite_classify") and not gateway.configured("rewrite_expand")
    configure_remote(store, purpose="rewrite_expand")
    assert gateway.configured("rewrite_expand") and not gateway.configured("rewrite_classify")


@pytest.mark.asyncio
async def test_rewrite_purpose_generates_json(store):
    configure_remote(store, purpose="rewrite_expand")
    gateway = ModelGateway(store, client=mock_client(lambda request: chat_response('{"reformulated_queries": ["q"]}')))
    assert await gateway.generate_json("rewrite_expand", "system", {"prompt": "p"}) == {"reformulated_queries": ["q"]}
    assert "reformulated_queries" in load_prompt("rewrite_expand")
    assert "intent" in load_prompt("rewrite_classify")


@pytest.mark.parametrize("base_url,local", [
    ("http://127.0.0.1:11434/v1", True), ("http://localhost:8000/v1", True),
    ("https://models.example/v1", False), ("http://user:pw@127.0.0.1/v1", False),
])
def test_is_local_by_purpose(store, base_url, local):
    store.set_config("model_providers", [{"id": "p", "base_url": base_url, "model": "m", "api_type": "openai"}])
    store.set_config("model_purposes", {"rewrite_expand": {"provider_id": "p", "model": "m"}})
    gateway = ModelGateway(store)
    assert gateway.is_local("rewrite_expand") is local
    assert gateway.is_local("rewrite_classify") is False  # not configured


@pytest.mark.asyncio
@pytest.mark.parametrize("effort", [None, "minimal"])
async def test_reasoning_effort_is_sent_only_when_configured(store, effort):
    configure_remote(store, purpose="rewrite_expand")
    if effort:
        purposes = store.get_config("model_purposes")
        purposes["rewrite_expand"]["reasoning_effort"] = effort
        store.set_config("model_purposes", purposes)
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return chat_response('{"reformulated_queries": []}')

    gateway = ModelGateway(store, client=mock_client(handler))
    await gateway.generate_json("rewrite_expand", "system", {})
    assert bodies[0].get("reasoning_effort") == effort


def test_unknown_reasoning_effort_is_rejected(store):
    configure_remote(store, purpose="rewrite_expand")
    purposes = store.get_config("model_purposes")
    purposes["rewrite_expand"]["reasoning_effort"] = "none"
    store.set_config("model_purposes", purposes)
    with pytest.raises(ModelGatewayConfigError):
        ModelGateway(store)._route("rewrite_expand")


def fixed_temperature_handler(bodies: list[dict]):
    """A provider that, like kimi-k3 on Ark, rejects any temperature other than its default."""
    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if body.get("temperature", 1) != 1:
            return httpx.Response(400, json={"error": {"message": "`temperature` only 1 is allowed for this model"}})
        return chat_response('{"ok": true}')
    return handler


@pytest.mark.asyncio
async def test_model_with_a_fixed_temperature_is_retried_without_it_and_remembered(store):
    configure_remote(store)
    bodies: list[dict] = []
    async with mock_client(fixed_temperature_handler(bodies)) as client:
        gateway = ModelGateway(store, client=client)
        assert await gateway.generate_json("extract", "system", {}) == {"ok": True}
        assert await gateway.generate_json("extract", "system", {}) == {"ok": True}
    assert [b.get("temperature") for b in bodies] == [0, None, None]


@pytest.mark.asyncio
async def test_fixed_temperature_also_applies_to_the_connection_test(store):
    configure_remote(store)
    bodies: list[dict] = []
    async with mock_client(fixed_temperature_handler(bodies)) as client:
        assert (await ModelGateway(store, client=client).test_connection("extract"))["ok"] is True
    assert "temperature" not in bodies[-1]


@pytest.mark.asyncio
async def test_other_bad_requests_are_not_retried(store):
    configure_remote(store)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(400, json={"error": {"message": "max_tokens is too large"}})

    async with mock_client(handler) as client:
        with pytest.raises(ModelGatewayHTTPError, match="HTTP 400"):
            await ModelGateway(store, client=client).generate_json("extract", "system", {})
    assert len(calls) == 1


def configure_with_fallback(store: RuntimeStore, *, local_main: bool = False, local_backup: bool = False) -> None:
    store.set_secret("main_key", "sk-main-key-123456789012345")
    store.set_secret("backup_key", "sk-backup-key-12345678901234")
    store.set_config("model_providers", [
        {"id": "main", "base_url": "http://127.0.0.1:9/v1" if local_main else "https://main.example/v1",
         "model": "main-model", "api_type": "openai", "secret_ref": "main_key"},
        {"id": "backup", "base_url": "http://127.0.0.1:8/v1" if local_backup else "https://backup.example/v1",
         "model": "backup-model", "api_type": "openai", "secret_ref": "backup_key"},
    ])
    store.set_config("model_purposes", {"extract": {"provider_id": "main", "model": "",
                                                    "fallback": {"provider_id": "backup", "model": ""}}})


def routed(status_by_host: dict[str, int], hits: list[str]):
    def handler(request):
        host = request.url.host
        hits.append(host)
        status = status_by_host.get(host, 200)
        if status == 0:
            raise httpx.ConnectTimeout("timeout")
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "nope"}})
        return chat_response(json.dumps({"from": host}))
    return handler


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [0, 429, 503])
async def test_unavailable_main_model_falls_back_with_the_backups_own_key(store, status):
    configure_with_fallback(store)
    hits: list[str] = []
    seen_keys: list[str] = []

    def handler(request):
        seen_keys.append(request.headers.get("authorization", ""))
        return routed({"main.example": status}, hits)(request)

    async with mock_client(handler) as client:
        result = await ModelGateway(store, client=client).generate_json("extract", "s", {})
    assert result == {"from": "backup.example"}
    assert hits == ["main.example", "backup.example"]
    assert seen_keys[-1] == "Bearer sk-backup-key-12345678901234"
    assert store.db.execute("SELECT COUNT(*) FROM events_log WHERE kind=?", ("model.failover",)).fetchone()[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401])
async def test_request_errors_do_not_fall_back(store, status):
    configure_with_fallback(store)
    hits: list[str] = []
    async with mock_client(routed({"main.example": status}, hits)) as client:
        with pytest.raises(ModelGatewayHTTPError):
            await ModelGateway(store, client=client).generate_json("extract", "s", {})
    assert hits == ["main.example"]


@pytest.mark.asyncio
async def test_without_fallback_failures_are_raised_as_before(store):
    configure_remote(store)
    async with mock_client(lambda request: httpx.Response(503)) as client:
        with pytest.raises(ModelGatewayHTTPError, match="HTTP 503"):
            await ModelGateway(store, client=client).generate_json("extract", "s", {})


@pytest.mark.asyncio
async def test_main_model_is_skipped_after_repeated_outages_and_used_again_once_it_recovers(store, monkeypatch):
    configure_with_fallback(store)
    hits: list[str] = []
    status = {"main.example": 0}
    async with mock_client(routed(status, hits)) as client:
        gateway = ModelGateway(store, client=client)
        for _ in range(3):
            await gateway.generate_json("extract", "s", {})
        hits.clear()
        await gateway.generate_json("extract", "s", {})
        assert hits == ["backup.example"]  # skipped while cooling down
        status["main.example"] = 200
        import memhub.model_gateway as mg
        monkeypatch.setattr(mg.time, "monotonic", lambda: 1e12)
        hits.clear()
        assert await gateway.generate_json("extract", "s", {}) == {"from": "main.example"}
        assert hits == ["main.example"]


@pytest.mark.asyncio
async def test_a_local_main_model_never_falls_back_to_a_remote_one(store):
    configure_with_fallback(store, local_main=True)
    hits: list[str] = []
    async with mock_client(routed({"127.0.0.1": 503}, hits)) as client:
        with pytest.raises(ModelGatewayHTTPError):
            await ModelGateway(store, client=client).generate_json("extract", "s", {})
    assert hits == ["127.0.0.1"]


@pytest.mark.asyncio
async def test_connection_test_can_target_the_fallback(store):
    configure_with_fallback(store)
    hits: list[str] = []
    async with mock_client(routed({}, hits)) as client:
        result = await ModelGateway(store, client=client).test_connection("extract", fallback=True)
    assert result["provider"] == "backup" and hits == ["backup.example"]


def test_hub_sets_and_removes_a_fallback_and_route_model_keeps_it(tmp_path):
    from memhub.hub import MemoryHub
    hub = MemoryHub(tmp_path / "home", os_home=tmp_path)
    try:
        hub.configure_model_provider({"id": "main", "base_url": "https://main.example/v1", "model": "m"}, "sk-a",
                                     {"extract": {"provider_id": "main", "model": ""}})
        hub.configure_model_provider({"id": "backup", "base_url": "https://backup.example/v1", "model": "b"}, "sk-b")
        hub.set_fallback("extract", "backup", "b2")
        assert hub.model_status()["purposes"]["extract"]["fallback"] == {"provider_id": "backup", "model": "b2"}
        hub.route_model("extract", "main", "m2")
        assert hub.model_status()["purposes"]["extract"]["fallback"]["provider_id"] == "backup"
        with pytest.raises(ValueError):
            hub.set_fallback("extract", "main", "m2")
        with pytest.raises(ValueError):
            hub.set_fallback("embedding", "backup")
        hub.set_fallback("extract")
        assert "fallback" not in hub.model_status()["purposes"]["extract"]
    finally:
        hub.close()

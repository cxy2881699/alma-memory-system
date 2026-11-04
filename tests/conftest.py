from __future__ import annotations

from typing import Any

import pytest

from memhub.hub import MemoryHub


class FakeGateway:
    """Stands in for the model: returns queued JSON responses and records every payload."""

    def __init__(self, responses: list[Any] | None = None, configured: bool = True):
        self.responses = list(responses or [])
        self.calls: list[tuple[str, Any]] = []
        self._configured = configured

    def configured(self, purpose: str) -> bool:
        return self._configured

    def active_model_version(self, purpose: str) -> str:
        return "fake/model"

    async def generate_json(self, purpose: str, system: str, payload: Any) -> Any:
        self.calls.append((purpose, payload))
        return self.responses.pop(0) if self.responses else {"memories": []}

    async def test_connection(self, purpose: str) -> dict:
        return {"ok": True, "provider": "fake", "model": "model"}

    async def aclose(self) -> None:
        pass


def use_fake_gateway(hub: MemoryHub, responses: list[Any] | None = None, configured: bool = True) -> FakeGateway:
    fake = FakeGateway(responses, configured)
    hub.gateway = fake
    hub.cognition.gateway = fake
    return fake


@pytest.fixture
def hub(tmp_path):
    os_home = tmp_path / "os-home"
    os_home.mkdir()
    instance = MemoryHub(tmp_path / "hub-home", os_home=os_home)
    instance.set_device_name("macmini")
    instance.initialize()
    yield instance
    instance.close()


@pytest.fixture
def two_agents(hub):
    a = hub.register_agent("claude-code", "claude")["agent_id"]
    b = hub.register_agent("codex", "codex")["agent_id"]
    return a, b


@pytest.fixture
def project_dir(hub):
    folder = hub.os_home / "work" / "shop"
    folder.mkdir(parents=True)
    return str(folder)

from __future__ import annotations

import json

from memhub.model_gateway import REDACTED


def _marker(folder, data: dict) -> None:
    (folder / ".agent-memory.json").write_text(json.dumps(data), encoding="utf-8")


def test_local_remember_is_searchable_but_stays_out_of_git(hub, project_dir):
    _marker(__import__("pathlib").Path(project_dir), {"privacy": "local"})
    agent = hub.register_agent("claude-code", "claude")["agent_id"]

    result = hub.remember(agent, "LOCALONLY 客户密钥是 ORBIT-7", cwd=project_dir, scope="project")

    assert result["shared"] is False and result["privacy"] == "local_only"
    memory_id = result["memory_ids"][0]
    assert (hub.home / "repository" / "private_memories" / f"{memory_id}.json").is_file()
    assert not (hub.home / "repository" / "memories" / f"{memory_id}.json").exists()

    # Private means "not synced", not "not searchable" on this device.
    recalled = hub.recall(agent, "ORBIT-7", cwd=project_dir)
    assert any(item["memory"]["id"] == memory_id for item in recalled["items"])


def test_share_writes_explicit_memory_to_synced_repository(hub, project_dir):
    _marker(__import__("pathlib").Path(project_dir), {"privacy": "local"})
    agent = hub.register_agent("claude-code", "claude")["agent_id"]

    result = hub.remember(agent, "SHARED 这条要跨设备", cwd=project_dir, scope="project", share=True)

    assert result["shared"] is True
    memory_id = result["memory_ids"][0]
    assert (hub.home / "repository" / "memories" / f"{memory_id}.json").is_file()


def test_embedding_policy_defaults_to_local_for_private_folders(hub, project_dir):
    folder = __import__("pathlib").Path(project_dir)
    _marker(folder, {"privacy": "local"})
    assert hub.projects.privacy(project_dir) == "local_only"
    assert hub.projects.embedding_policy(project_dir) == "local"

    _marker(folder, {"privacy": "local", "embedding": "remote"})
    assert hub.projects.embedding_policy(project_dir) == "remote"

    (folder / ".agent-memory.json").write_text("{broken", encoding="utf-8")
    assert hub.projects.privacy(project_dir) == "incognito"
    assert hub.projects.embedding_policy(project_dir) == "local"


def test_remote_embedding_is_skipped_for_private_memories(hub, project_dir, monkeypatch):
    _marker(__import__("pathlib").Path(project_dir), {"privacy": "local"})
    agent = hub.register_agent("claude-code", "claude")["agent_id"]
    hub.remember(agent, "PRIVATEORBIT 不能被远程补向量", cwd=project_dir, scope="project")

    calls = []

    class RemoteEmbedder:
        dimensions = 4

        def configured(self):
            return True

        def is_local(self):
            return False

        def memory_lookup(self):
            return lambda memory: None

        def model_id(self):
            return "remote/model"

        def embed_memory(self, memory):
            calls.append(memory.id)
            raise AssertionError("private memory must not be embedded remotely")

    monkeypatch.setattr(hub, "embedder", RemoteEmbedder())
    assert hub.embed_backfill(limit=10) == 0
    assert calls == []


def test_recall_queries_are_redacted_before_logging(hub):
    agent = hub.register_agent("claude-code", "claude")["agent_id"]
    hub.remember(agent, "部署使用 Polar", scope="user")
    secret = "sk-test-super-secret-api-key-123456789"

    hub.hook_recall(agent, "session-redact", f"部署用什么 {secret}", cwd="")

    stored = hub.runtime.recent_deliveries(limit=1)[0]["query"]
    assert secret not in stored
    assert REDACTED in stored


def test_doctor_warns_when_a_local_folder_has_only_a_remote_embedder(hub, project_dir, monkeypatch):
    from pathlib import Path

    _marker(Path(project_dir), {"privacy": "local"})

    class RemoteEmbedder:
        def configured(self):
            return True

        def is_local(self):
            return False

    monkeypatch.setattr(hub, "embedder", RemoteEmbedder())
    result = hub.diagnostics(cwd=project_dir)

    warning = next((c for c in result["checks"] if c["name"].startswith("embedding:")), None)
    assert warning is not None and warning["status"] == "warning"
    assert "已降级" in warning["message"]
    assert warning["details"]["embedding"] == "local"


def test_doctor_is_quiet_when_the_embedder_is_local(hub, project_dir, monkeypatch):
    from pathlib import Path

    _marker(Path(project_dir), {"privacy": "local"})

    class LocalEmbedder:
        def configured(self):
            return True

        def is_local(self):
            return True

    monkeypatch.setattr(hub, "embedder", LocalEmbedder())
    result = hub.diagnostics(cwd=project_dir)

    assert not any(c["name"].startswith("embedding:") for c in result["checks"])


def test_graph_index_stores_the_effective_embedding_policy():
    from memhub.graph import _memory_row
    from memhub.models import Memory

    def row(**kwargs):
        return _memory_row(Memory(id="mem_x", type="fact", content="x", space="user/shared",
                                  source_agent="claude-code@device", **kwargs))["embedding_policy"]

    assert row() == "inherit"
    assert row(sync_remote=False) == "local"
    assert row(sync_remote=False, embedding_policy="remote") == "remote"

"""Optional vector recall.

Vectors are a cache keyed by (model, dimensions, text), stored outside the rebuildable index so a
rebuild never pays for embeddings twice. Two wire formats are supported:
- OpenAI-compatible `POST /embeddings`;
- Volcengine Ark multimodal `POST /embeddings/multimodal` (text and images in one vector space).
"""
from __future__ import annotations

import hashlib
import math
import sqlite3
import threading
import time
from array import array
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .model_gateway import ModelGateway, ModelGatewayConfigError, redact_text


def _key(model: str, dimensions: int, text: str) -> str:
    return hashlib.sha256(f"{model}\x1f{dimensions}\x1f{text}".encode("utf-8")).hexdigest()


def memory_text(memory) -> str:
    return memory.searchable_text()


def _normalize(vector: list[float]) -> array:
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return array("f", (v / norm for v in vector))


def dot(a: array, b: array) -> float:
    return sum(x * y for x, y in zip(a, b))


class EmbeddingStore:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=15)
        self.db.execute("CREATE TABLE IF NOT EXISTS vectors(key TEXT PRIMARY KEY, vector BLOB NOT NULL, created_at REAL NOT NULL)")
        self.db.commit()
        self._lock = threading.Lock()
        self._memo: dict[str, array] = {}

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def get(self, key: str) -> array | None:
        if key in self._memo:
            return self._memo[key]
        with self._lock:
            row = self.db.execute("SELECT vector FROM vectors WHERE key=?", (key,)).fetchone()
        if row is None:
            return None
        vector = array("f")
        vector.frombytes(row[0])
        self._memo[key] = vector
        return vector

    def put(self, key: str, vector: array) -> None:
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO vectors(key,vector,created_at) VALUES(?,?,?)", (key, vector.tobytes(), time.time()))
            self.db.commit()
        self._memo[key] = vector

    def count(self) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]


class Embedder:
    """Synchronous so it can run from request threads and worker threads alike."""

    def __init__(self, gateway: ModelGateway, store: EmbeddingStore, dimensions: int = 1024, timeout: float = 8.0):
        self.gateway = gateway
        self.store = store
        self.dimensions = dimensions
        self.timeout = timeout
        # A reused TLS connection answers in ~0.5s instead of 1s+ (and avoids rare minute-long stalls
        # on fresh connections), so idle connections are kept and warmed by `warm()`.
        self._client = httpx.Client(timeout=timeout, limits=httpx.Limits(keepalive_expiry=90))

    def warm(self) -> None:
        """Keep a connection to the embedding provider open; the request itself is not billed."""
        if not self.configured():
            return
        provider = self.gateway._route("embedding").provider
        api_key = self.gateway.store.get_secret(provider.secret_ref) if provider.secret_ref else ""
        try:
            self._client.get(f"{provider.base_url}/models", timeout=5,
                             headers={"Authorization": f"Bearer {api_key}"} if api_key else None)
        except httpx.HTTPError:
            pass

    def close(self) -> None:
        self._client.close()

    def configured(self) -> bool:
        return self.gateway.configured("embedding")

    def is_local(self) -> bool:
        """True when the embedding endpoint is on this machine (Ollama, local server)."""
        if not self.configured():
            return False
        try:
            provider = self.gateway._route("embedding").provider
        except Exception:
            return False
        if provider.api_type != "openai":
            return False
        host = urlsplit(provider.base_url).hostname
        return host in {"127.0.0.1", "localhost", "::1"}

    def model_id(self) -> str:
        return self.gateway.active_model_version("embedding")

    def key(self, text: str) -> str:
        return _key(self.model_id(), self.dimensions, text)

    def cached(self, text: str) -> array | None:
        return self.store.get(self.key(text)) if self.configured() else None

    def memory_lookup(self):
        """Cache-only vector lookup for memories; never calls the network."""
        model = self.model_id()
        return lambda memory: self.store.get(_key(model, self.dimensions, memory_text(memory)))

    def embed_memory(self, memory) -> array:
        return self.embed(memory_text(memory))

    def _multimodal(self, model: str) -> bool:
        return "vision" in model or "multimodal" in model

    def embed(self, text: str, timeout: float | None = None) -> array:
        """Embed one text, reusing the cache. Raises on configuration or network errors."""
        key = self.key(text)
        cached = self.store.get(key)
        if cached is not None:
            return cached
        text = redact_text(text.strip())[:8000]
        route = self.gateway._route("embedding")
        provider = route.provider
        if provider.api_type != "openai":
            raise ModelGatewayConfigError("embeddings need an HTTP provider")
        api_key = self.gateway.store.get_secret(provider.secret_ref) if provider.secret_ref else ""
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {api_key}"} if api_key else {})}
        started = time.perf_counter()
        if self._multimodal(route.model):
            body: dict[str, Any] = {"model": route.model, "input": [{"type": "text", "text": text}], "dimensions": self.dimensions}
            url = f"{provider.base_url}/embeddings/multimodal"
        else:
            body = {"model": route.model, "input": [text], "dimensions": self.dimensions}
            url = f"{provider.base_url}/embeddings"
        try:
            response = self._client.post(url, headers=headers, json=body, timeout=timeout or self.timeout)
            if response.is_error:
                raise ModelGatewayConfigError(f"embedding provider returned HTTP {response.status_code}")
            data = response.json().get("data")
            raw = data["embedding"] if isinstance(data, dict) else data[0]["embedding"]
            vector = _normalize([float(v) for v in raw])
        except Exception as exc:
            self.gateway.store.log_model_call("embedding", provider.id, route.model, False,
                                              (time.perf_counter() - started) * 1000, error=type(exc).__name__)
            raise
        self.gateway.store.log_model_call("embedding", provider.id, route.model, True, (time.perf_counter() - started) * 1000,
                                          max(1, len(text) // 2), 0)
        self.store.put(key, vector)
        return vector

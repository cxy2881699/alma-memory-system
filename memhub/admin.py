"""Local administration credentials.

The admin token is stored in the runtime secret store and mirrored to
``<home>/admin-token`` for the user.  The file is a convenience copy, not the
source of truth, so rotating it must update both the file and the store.
"""
from __future__ import annotations

import secrets
from pathlib import Path

from .runtime import RuntimeStore


def token_path(home: str | Path) -> Path:
    return Path(home).expanduser().resolve() / "admin-token"


def write_token(home: str | Path, token: str) -> Path:
    path = token_path(home)
    path.write_text(token + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def ensure_token(home: str | Path, runtime: RuntimeStore) -> str:
    token = runtime.get_secret("admin_token") or secrets.token_urlsafe(32)
    runtime.set_secret("admin_token", token)
    write_token(home, token)
    return token


def rotate_local(home: str | Path) -> tuple[str, Path]:
    """Rotate without a running Hub; the next start picks up the new token."""
    token = secrets.token_urlsafe(32)
    store = RuntimeStore(Path(home).expanduser().resolve() / "runtime.db")
    try:
        store.set_secret("admin_token", token)
    finally:
        store.close()
    return token, write_token(home, token)

from __future__ import annotations

import errno
import json
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import iso_now, stable_id


def _process_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        return exc.errno == errno.EPERM
    return True


class RuntimeStore:
    """Local-only runtime state. Nothing here is required to rebuild memory content."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # The Hub service and `mem` commands share this file; wait instead of failing on a busy write.
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS secrets(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS agent_tokens(
              agent_id TEXT PRIMARY KEY, token TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jobs(
              id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
              status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
              available_at REAL NOT NULL, last_error TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL, owner_pid INTEGER
            );
            CREATE UNIQUE INDEX IF NOT EXISTS jobs_unique_pending
              ON jobs(kind, payload) WHERE status IN ('pending','running');
            CREATE TABLE IF NOT EXISTS model_calls(
              id INTEGER PRIMARY KEY AUTOINCREMENT, purpose TEXT NOT NULL,
              provider TEXT NOT NULL, model TEXT NOT NULL, ok INTEGER NOT NULL,
              latency_ms REAL NOT NULL, input_tokens INTEGER NOT NULL DEFAULT 0,
              output_tokens INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS deliveries(
              id INTEGER PRIMARY KEY AUTOINCREMENT, agent_id TEXT NOT NULL,
              session_id TEXT NOT NULL, query TEXT NOT NULL, memory_ids TEXT NOT NULL,
              strategy_version TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events_log(
              id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
              payload TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS session_memories(
              session_key TEXT NOT NULL, memory_id TEXT NOT NULL, delivered_at REAL NOT NULL,
              PRIMARY KEY(session_key, memory_id)
            );
            CREATE TABLE IF NOT EXISTS pending_context(
              id INTEGER PRIMARY KEY AUTOINCREMENT, session_key TEXT NOT NULL,
              text TEXT NOT NULL, created_at REAL NOT NULL, taken_at REAL
            );
            CREATE INDEX IF NOT EXISTS pending_context_session ON pending_context(session_key, taken_at);
            CREATE TABLE IF NOT EXISTS transcripts(
              path TEXT PRIMARY KEY, agent_id TEXT NOT NULL, sent INTEGER NOT NULL,
              mtime REAL NOT NULL, skip INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS session_prompts(
              key TEXT PRIMARY KEY, agent_id TEXT NOT NULL, session_id TEXT NOT NULL,
              prompt TEXT NOT NULL, cwd TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS recall_events(
              id INTEGER PRIMARY KEY AUTOINCREMENT, memory_id TEXT NOT NULL,
              session_id TEXT NOT NULL, agent_id TEXT NOT NULL, day TEXT NOT NULL, at REAL NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS recall_events_unique
              ON recall_events(memory_id, session_id, day);
            CREATE INDEX IF NOT EXISTS recall_events_at ON recall_events(at);
            CREATE TABLE IF NOT EXISTS session_prompt_history(
              id INTEGER PRIMARY KEY AUTOINCREMENT, agent_id TEXT NOT NULL, session_id TEXT NOT NULL,
              prompt TEXT NOT NULL, cwd TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS sph_session ON session_prompt_history(agent_id, session_id, id DESC);
            """
        )
        self.db.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(jobs)")}
        if "owner_pid" not in columns:
            self.db.execute("ALTER TABLE jobs ADD COLUMN owner_pid INTEGER")
        sm_columns = {row[1] for row in self.db.execute("PRAGMA table_info(session_memories)")}
        if "turn_seq" not in sm_columns:
            self.db.execute("ALTER TABLE session_memories ADD COLUMN turn_seq INTEGER NOT NULL DEFAULT 0")
        if "state_token" not in sm_columns:
            self.db.execute("ALTER TABLE session_memories ADD COLUMN state_token TEXT NOT NULL DEFAULT ''")
        if "compensated_token" not in sm_columns:
            self.db.execute("ALTER TABLE session_memories ADD COLUMN compensated_token TEXT NOT NULL DEFAULT ''")
        sp_columns = {row[1] for row in self.db.execute("PRAGMA table_info(session_prompts)")}
        if "turn_seq" not in sp_columns:
            self.db.execute("ALTER TABLE session_prompts ADD COLUMN turn_seq INTEGER NOT NULL DEFAULT 0")
        self.db.commit()
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
        try:
            self._backfill_recall_events()
        except Exception:
            # Recall history is nice-to-have; never keep the Hub from starting.
            pass

    def _backfill_recall_events(self) -> None:
        """Seed per-memory recall history from deliveries that still exist.

        Deliveries are pruned after 30 days, so this runs once and then the dedicated
        recall_events table keeps counting; the graph can then offer 90-day and all-time
        windows without depending on the short-lived delivery log.
        """
        if self.get_config("recall_events_backfilled"):
            return
        rows = self.db.execute(
            "SELECT agent_id,session_id,memory_ids,created_at FROM deliveries "
            "WHERE strategy_version LIKE 'recall-v2%'"
        ).fetchall()
        inserts = []
        for row in rows:
            try:
                memory_ids = json.loads(row["memory_ids"] or "[]")
            except ValueError:
                continue
            created = str(row["created_at"] or "")
            try:
                at = datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp()
            except ValueError:
                at = time.time()
            day = created[:10] or datetime.fromtimestamp(at, tz=timezone.utc).strftime("%Y-%m-%d")
            inserts.extend((str(m), row["session_id"], row["agent_id"], day, at)
                           for m in memory_ids if isinstance(m, str))
        if inserts:
            self.db.executemany(
                "INSERT OR IGNORE INTO recall_events(memory_id,session_id,agent_id,day,at) VALUES(?,?,?,?,?)",
                inserts,
            )
            self.db.commit()
        self.set_config("recall_events_backfilled", True)

    def close(self) -> None:
        self.db.close()

    def set_config(self, key: str, value: Any) -> None:
        with self._lock:
            self.db.execute(
                "INSERT INTO config(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )
            self.db.commit()

    def get_config(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def settings(self) -> dict[str, Any]:
        from .defaults import merged

        return merged(self.get_config("settings", {}))

    def set_secret(self, key: str, value: str) -> None:
        if not value:
            return
        with self._lock:
            self.db.execute(
                "INSERT INTO secrets(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self.db.commit()

    def get_secret(self, key: str) -> str:
        row = self.db.execute("SELECT value FROM secrets WHERE key=?", (key,)).fetchone()
        return row["value"] if row else ""

    def issue_agent_token(self, agent_id: str) -> str:
        token = "mem_" + secrets.token_urlsafe(24)
        with self._lock:
            self.db.execute(
                "INSERT INTO agent_tokens(agent_id,token,created_at) VALUES(?,?,?) "
                "ON CONFLICT(agent_id) DO UPDATE SET token=excluded.token",
                (agent_id, token, iso_now()),
            )
            self.db.commit()
        return token

    def verify_agent(self, agent_id: str, token: str) -> bool:
        row = self.db.execute("SELECT token FROM agent_tokens WHERE agent_id=?", (agent_id,)).fetchone()
        return bool(row and secrets.compare_digest(row["token"], token))

    def agent_token(self, agent_id: str) -> str:
        row = self.db.execute("SELECT token FROM agent_tokens WHERE agent_id=?", (agent_id,)).fetchone()
        return row["token"] if row else ""

    def revoke_agent_token(self, agent_id: str) -> None:
        with self._lock:
            self.db.execute("DELETE FROM agent_tokens WHERE agent_id=?", (agent_id,))
            self.db.commit()

    def agent_for_token(self, token: str) -> str:
        if not token:
            return ""
        for row in self.db.execute("SELECT agent_id, token FROM agent_tokens").fetchall():
            if secrets.compare_digest(row["token"], token):
                return row["agent_id"]
        return ""

    # ------------------------------------------------------------------ per-session delivery
    def delivered_records(self, session_key: str, within_seconds: float) -> dict[str, dict[str, Any]]:
        cutoff = time.time() - within_seconds
        rows = self.db.execute(
            "SELECT memory_id, delivered_at, turn_seq, state_token, compensated_token "
            "FROM session_memories WHERE session_key=? AND delivered_at>=?",
            (session_key, cutoff),
        ).fetchall()
        return {
            r["memory_id"]: {
                "delivered_at": float(r["delivered_at"]),
                "turn_seq": int(r["turn_seq"] or 0),
                "state_token": str(r["state_token"] or ""),
                "compensated_token": str(r["compensated_token"] or ""),
            }
            for r in rows
        }

    def delivered_recently(self, session_key: str, within_seconds: float, *,
                           current_turn: int | None = None, max_turns: int = 0,
                           current_states: dict[str, str] | None = None) -> set[str]:
        records = self.delivered_records(session_key, within_seconds)
        out: set[str] = set()
        for mid, info in records.items():
            if current_turn is not None and max_turns > 0 and info["turn_seq"] > 0:
                if (current_turn - info["turn_seq"]) >= max_turns:
                    continue
            if current_states is not None and mid in current_states and info["state_token"]:
                if current_states[mid] != info["state_token"]:
                    continue
            out.add(mid)
        return out

    def mark_delivered(self, session_key: str, memory_ids: list[str], *,
                       turn_seq: int = 0, state_tokens: dict[str, str] | None = None) -> None:
        if not memory_ids:
            return
        now = time.time()
        tokens = state_tokens or {}
        with self._lock:
            self.db.executemany(
                "INSERT INTO session_memories(session_key,memory_id,delivered_at,turn_seq,state_token,compensated_token) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(session_key,memory_id) DO UPDATE SET "
                "delivered_at=excluded.delivered_at, turn_seq=excluded.turn_seq, "
                "state_token=CASE WHEN excluded.state_token<>'' THEN excluded.state_token ELSE session_memories.state_token END, "
                "compensated_token=CASE WHEN excluded.compensated_token<>'' THEN excluded.compensated_token ELSE session_memories.compensated_token END",
                [(session_key, m, now, int(turn_seq), tokens.get(m, ""), tokens.get(m, "")) for m in memory_ids],
            )
            self.db.commit()

    def mark_compensated(self, session_key: str, compensated: dict[str, str]) -> None:
        if not compensated:
            return
        with self._lock:
            self.db.executemany(
                "UPDATE session_memories SET compensated_token=? WHERE session_key=? AND memory_id=?",
                [(tok, session_key, mid) for mid, tok in compensated.items()],
            )
            self.db.commit()

    def put_pending_context(self, session_key: str, text: str) -> None:
        with self._lock:
            self.db.execute("INSERT INTO pending_context(session_key,text,created_at) VALUES(?,?,?)", (session_key, text, time.time()))
            self.db.commit()

    def take_pending_context_rows(self, session_key: str, max_age_seconds: float = 3600) -> list[tuple[int, str]]:
        with self._lock:
            try:
                # A write transaction makes the read-and-mark operation exclusive
                # across independent Hub and CLI connections, not just threads.
                self.db.execute("BEGIN IMMEDIATE")
                rows = self.db.execute(
                    "SELECT id,text FROM pending_context WHERE session_key=? AND taken_at IS NULL AND created_at>=? ORDER BY id",
                    (session_key, time.time() - max_age_seconds),
                ).fetchall()
                if rows:
                    self.db.execute(
                        f"UPDATE pending_context SET taken_at=? WHERE id IN ({','.join('?' * len(rows))})",
                        [time.time(), *[r["id"] for r in rows]],
                    )
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise
        return [(int(r["id"]), str(r["text"])) for r in rows]

    def restore_pending_context(self, row_ids: list[int]) -> None:
        if not row_ids:
            return
        with self._lock:
            self.db.execute(
                f"UPDATE pending_context SET taken_at=NULL WHERE id IN ({','.join('?' * len(row_ids))})",
                row_ids,
            )
            self.db.commit()

    def take_pending_context(self, session_key: str, max_age_seconds: float = 3600) -> list[str]:
        return [text for _, text in self.take_pending_context_rows(session_key, max_age_seconds)]

    # ------------------------------------------------------------------ session prompts
    def set_session_prompt(self, agent_id: str, session_id: str, prompt: str, cwd: str = "") -> int:
        """Remember what the user just asked, increment the session's turn counter, and return it."""
        if not session_id or not prompt:
            return 0
        key = f"{agent_id}|{session_id}"
        with self._lock:
            self.db.execute(
                "INSERT INTO session_prompts(key,agent_id,session_id,prompt,cwd,updated_at,turn_seq) VALUES(?,?,?,?,?,?,1) "
                "ON CONFLICT(key) DO UPDATE SET agent_id=excluded.agent_id,session_id=excluded.session_id,"
                "prompt=excluded.prompt,cwd=excluded.cwd,updated_at=excluded.updated_at,"
                "turn_seq=session_prompts.turn_seq+1",
                (key, agent_id, session_id, prompt, cwd, time.time()),
            )
            row = self.db.execute("SELECT turn_seq FROM session_prompts WHERE key=?", (key,)).fetchone()
            self.db.commit()
        return int(row["turn_seq"]) if row else 1

    def session_turn_seq(self, agent_id: str, session_id: str) -> int:
        if not session_id:
            return 0
        row = self.db.execute("SELECT turn_seq FROM session_prompts WHERE key=?", (f"{agent_id}|{session_id}",)).fetchone()
        return int(row["turn_seq"]) if row else 0

    def get_session_prompt(self, agent_id: str, session_id: str, max_age_seconds: float = 7 * 86400) -> dict[str, Any] | None:
        if not session_id:
            return None
        row = self.db.execute(
            "SELECT prompt,cwd,updated_at FROM session_prompts WHERE key=? AND updated_at>=?",
            (f"{agent_id}|{session_id}", time.time() - max_age_seconds),
        ).fetchone()
        return dict(row) if row else None

    def push_session_prompt_history(self, agent_id: str, session_id: str, prompt: str, cwd: str = "",
                                    keep: int = 5, max_chars: int = 300) -> None:
        """Append this turn's prompt and keep only the newest `keep` for the session."""
        if not session_id or not prompt:
            return
        with self._lock:
            self.db.execute(
                "INSERT INTO session_prompt_history(agent_id,session_id,prompt,cwd,created_at) VALUES(?,?,?,?,?)",
                (agent_id, session_id, prompt[:max_chars], cwd, time.time()),
            )
            self.db.execute(
                "DELETE FROM session_prompt_history WHERE agent_id=? AND session_id=? AND id NOT IN ("
                "SELECT id FROM session_prompt_history WHERE agent_id=? AND session_id=? ORDER BY id DESC LIMIT ?)",
                (agent_id, session_id, agent_id, session_id, keep),
            )
            self.db.commit()

    def get_session_prompt_history(self, agent_id: str, session_id: str, limit: int = 3) -> list[dict[str, str]]:
        """The newest `limit` prompts with their folders, oldest first.

        Called before pushing the current turn, so it excludes it. The folder lets the caller keep
        private-folder prompts away from remote models."""
        if not session_id:
            return []
        rows = self.db.execute(
            "SELECT prompt,cwd FROM session_prompt_history WHERE agent_id=? AND session_id=? ORDER BY id DESC LIMIT ?",
            (agent_id, session_id, limit),
        ).fetchall()
        return [{"prompt": row["prompt"], "cwd": row["cwd"]} for row in reversed(rows)]

    # ------------------------------------------------------------------ transcript progress
    def transcript_state(self, path: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM transcripts WHERE path=?", (path,)).fetchone()
        return dict(row) if row else None

    def set_transcript_state(self, path: str, agent_id: str, sent: int, mtime: float, skip: bool = False) -> None:
        with self._lock:
            self.db.execute(
                "INSERT INTO transcripts(path,agent_id,sent,mtime,skip) VALUES(?,?,?,?,?) "
                "ON CONFLICT(path) DO UPDATE SET agent_id=excluded.agent_id,sent=excluded.sent,mtime=excluded.mtime,skip=excluded.skip",
                (path, agent_id, sent, mtime, int(skip)),
            )
            self.db.commit()

    def transcript_states(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute("SELECT * FROM transcripts ORDER BY mtime DESC")]

    def release_job(self, job_id: str) -> None:
        """Put a claimed job back without counting the attempt (e.g. no model configured yet)."""
        with self._lock:
            self.db.execute(
                "UPDATE jobs SET status='pending',attempts=MAX(0,attempts-1),available_at=?,updated_at=?,owner_pid=NULL WHERE id=?",
                (time.time() + 60, iso_now(), job_id),
            )
            self.db.commit()

    def prune(self, keep_days: int = 30) -> dict[str, int]:
        """Drop local bookkeeping that is no longer useful. Memory content lives in Git and is never touched."""
        cutoff = time.time() - keep_days * 86400
        cutoff_iso = datetime.fromtimestamp(cutoff, tz=timezone.utc).isoformat()
        statements = {
            "jobs": ("DELETE FROM jobs WHERE status='done' AND updated_at<?", cutoff_iso),
            "deliveries": ("DELETE FROM deliveries WHERE created_at<?", cutoff_iso),
            "model_calls": ("DELETE FROM model_calls WHERE created_at<?", cutoff_iso),
            "events_log": ("DELETE FROM events_log WHERE created_at<?", cutoff_iso),
            "session_memories": ("DELETE FROM session_memories WHERE delivered_at<?", time.time() - 3 * 86400),
            "pending_context": ("DELETE FROM pending_context WHERE taken_at IS NOT NULL OR created_at<?", time.time() - 86400),
            "session_prompts": ("DELETE FROM session_prompts WHERE updated_at<?", time.time() - 7 * 86400),
            "session_prompt_history": ("DELETE FROM session_prompt_history WHERE created_at<?", time.time() - 7 * 86400),
        }
        removed = {}
        with self._lock:
            for name, (sql, value) in statements.items():
                removed[name] = self.db.execute(sql, (value,)).rowcount
            self.db.commit()
        return removed

    def enqueue(self, kind: str, payload: dict[str, Any], available_at: float | None = None) -> str:
        job_id = stable_id("job", kind, json.dumps(payload, sort_keys=True, ensure_ascii=False))
        now = iso_now()
        with self._lock:
            self.db.execute(
                "INSERT OR IGNORE INTO jobs(id,kind,payload,status,available_at,created_at,updated_at) "
                "VALUES(?,?,?, 'pending',?,?,?)",
                (job_id, kind, json.dumps(payload, ensure_ascii=False, sort_keys=True), available_at or time.time(), now, now),
            )
            self.db.commit()
        return job_id

    def claim(self, kind: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            sql = "SELECT * FROM jobs WHERE status='pending' AND available_at<=?"
            params: list[Any] = [time.time()]
            if kind:
                sql += " AND kind=?"
                params.append(kind)
            row = self.db.execute(sql + " ORDER BY created_at LIMIT 1", params).fetchone()
            if not row:
                self.db.commit()
                return None
            self.db.execute(
                "UPDATE jobs SET status='running',attempts=attempts+1,updated_at=?,owner_pid=? WHERE id=?",
                (iso_now(), os.getpid(), row["id"]),
            )
            self.db.commit()
            result = dict(row)
            result["owner_pid"] = os.getpid()
            result["attempts"] += 1
            result["payload"] = json.loads(result["payload"])
            return result

    def recover_stale_jobs(self, max_age_seconds: int = 60) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)
        recovered = 0
        with self._lock:
            try:
                self.db.execute("BEGIN IMMEDIATE")
                rows = self.db.execute("SELECT id,updated_at,owner_pid FROM jobs WHERE status='running'").fetchall()
                for row in rows:
                    updated = datetime.fromisoformat(row["updated_at"].replace("Z", "+00:00"))
                    # NULL is retained only for legacy claims made before owner
                    # tracking. New claims always have a PID and are recoverable
                    # only after that process is gone.
                    owner_missing = row["owner_pid"] is not None and not _process_alive(row["owner_pid"])
                    if updated <= cutoff and (row["owner_pid"] is None or owner_missing):
                        self.db.execute(
                            "UPDATE jobs SET status='pending',available_at=?,last_error=?,owner_pid=NULL WHERE id=?",
                            (time.time(), "recovered interrupted job", row["id"]),
                        )
                        recovered += 1
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise
        return recovered

    def complete_job(self, job_id: str) -> None:
        with self._lock:
            self.db.execute("UPDATE jobs SET status='done',updated_at=?,last_error='',owner_pid=NULL WHERE id=?", (iso_now(), job_id))
            self.db.commit()

    def fail_job(self, job_id: str, error: str, retry: bool = True) -> None:
        with self._lock:
            row = self.db.execute("SELECT attempts FROM jobs WHERE id=?", (job_id,)).fetchone()
            attempts = row["attempts"] if row else 1
            status = "pending" if retry and attempts < 5 else "failed"
            delay = min(300, 2 ** attempts)
            self.db.execute(
                "UPDATE jobs SET status=?,last_error=?,available_at=?,updated_at=?,owner_pid=NULL WHERE id=?",
                (status, error[:4000], time.time() + delay, iso_now(), job_id),
            )
            self.db.commit()

    def list_jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def log_model_call(
        self,
        purpose: str,
        provider: str,
        model: str,
        ok: bool,
        latency_ms: float,
        input_tokens: int = 0,
        output_tokens: int = 0,
        error: str = "",
    ) -> None:
        with self._lock:
            self.db.execute(
                "INSERT INTO model_calls(purpose,provider,model,ok,latency_ms,input_tokens,output_tokens,error,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (purpose, provider, model, int(ok), latency_ms, input_tokens, output_tokens, error[:1000], iso_now()),
            )
            self.db.commit()

    def log_delivery(self, agent_id: str, session_id: str, query: str, memory_ids: list[str], strategy: str) -> None:
        # Recall questions can contain a pasted key or token. Keep the console useful without
        # storing the secret: redact before the query reaches the runtime database.
        from .model_gateway import redact_text

        query = redact_text(query)
        now = time.time()
        with self._lock:
            self.db.execute(
                "INSERT INTO deliveries(agent_id,session_id,query,memory_ids,strategy_version,created_at) VALUES(?,?,?,?,?,?)",
                (agent_id, session_id, query, json.dumps(memory_ids), strategy, iso_now()),
            )
            # Only automatic Agent recalls count as "use"; manual CLI queries are not usage.
            if strategy.startswith("recall-v2") and memory_ids:
                day = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
                self.db.executemany(
                    "INSERT OR IGNORE INTO recall_events(memory_id,session_id,agent_id,day,at) VALUES(?,?,?,?,?)",
                    [(m, session_id, agent_id, day, now) for m in memory_ids],
                )
            self.db.commit()

    def recall_rows(self, days: float | None = None) -> list[dict[str, Any]]:
        """Per-memory recall history, already deduplicated per session and day."""
        sql = "SELECT memory_id,session_id,agent_id,day,at FROM recall_events"
        params: tuple[Any, ...] = ()
        if days:
            sql += " WHERE at>=?"
            params = (time.time() - days * 86400,)
        return [dict(row) for row in self.db.execute(sql, params).fetchall()]

    def recall_counts(self, days: float | None = None) -> dict[str, int]:
        return {row["memory_id"]: row["n"] for row in self.db.execute(
            "SELECT memory_id,COUNT(*) n FROM recall_events"
            + (" WHERE at>=?" if days else "")
            + " GROUP BY memory_id",
            ((time.time() - days * 86400,) if days else ()),
        ).fetchall()}

    def audit(self, kind: str, payload: dict[str, Any]) -> None:
        from .model_gateway import redact_data

        safe = redact_data(json.loads(json.dumps(payload, ensure_ascii=False, default=str)))
        with self._lock:
            self.db.execute("INSERT INTO events_log(kind,payload,created_at) VALUES(?,?,?)", (kind, json.dumps(safe, ensure_ascii=False), iso_now()))
            self.db.commit()

    def stats(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for status in ("pending", "running", "failed", "done"):
            row = self.db.execute("SELECT COUNT(*) n FROM jobs WHERE status=?", (status,)).fetchone()
            result[f"jobs_{status}"] = row["n"]
        row = self.db.execute(
            "SELECT COUNT(*) calls, SUM(ok) ok, COALESCE(SUM(input_tokens),0) input_tokens, "
            "COALESCE(SUM(output_tokens),0) output_tokens, COALESCE(AVG(latency_ms),0) avg_latency_ms FROM model_calls"
        ).fetchone()
        result["models"] = dict(row)
        row = self.db.execute("SELECT COUNT(*) n FROM deliveries").fetchone()
        result["deliveries"] = row["n"]
        return result

    def recent_model_calls(self, limit: int = 50) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT * FROM model_calls ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]

    def delivered_before(self, agent_id: str, session_id: str, until: str, limit: int = 2) -> list[str]:
        """Ids injected into the session's latest `limit` recalls up to `until` (ISO time), newest first.

        A turn is captured after its prompt was answered, so these are what the Agent was shown
        while answering it and the turn before."""
        with self._lock:
            rows = self.db.execute(
                "SELECT memory_ids FROM deliveries WHERE agent_id=? AND session_id=? AND created_at<=? "
                "AND strategy_version LIKE 'recall-v2%' ORDER BY id DESC LIMIT ?",
                (agent_id, session_id, until, limit)).fetchall()
        return list(dict.fromkeys(i for r in rows for i in json.loads(r["memory_ids"])))

    def recent_deliveries(self, limit: int = 50) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT * FROM deliveries ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]

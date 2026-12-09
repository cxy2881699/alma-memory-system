"""Daytime drafts: what extraction and the user's explicit operations propose, until the night decides.

Kept in its own SQLite file (`drafts.db`), not in the index: the index is dropped and rebuilt from Git
whenever its schema changes, and drafts are not in Git. A lost drafts.db is recovered by extracting
again the turns no cognitive commit cites (`Cognition.recover_drafts`).

One row per proposed change. `kind` says what the payload is: a memory (the proposed new state), or an
entity, episode or relation the same extraction produced. `op` is the proposal: add, support, update,
supersede, dispute (extraction) or explicit, revise, deprecate, undo (the user). `target_id` is the
formal memory the proposal changes; empty for a new memory. `night_id` is empty while pending.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Literal

from pydantic import BaseModel, Field

from .models import Memory, stable_id, utcnow
from .text import relevance, terms

DraftKind = Literal["memory", "entity", "episode", "relation"]
# Proposals that change what a formal memory says; recall shows them under that memory the same day.
CORRECTION_OPS = frozenset({"revise", "supersede", "dispute", "deprecate", "undo", "update"})
# Proposals whose memory says something new and can be recalled on its own.
CONTENT_OPS = frozenset({"add", "explicit", "supersede", "dispute", "revise", "update", "undo"})
# Explicit operations a later undo withdraws before they reach the night.
USER_OPS = frozenset({"explicit", "revise", "deprecate", "undo"})
CANCELLED = "cancelled"


class Draft(BaseModel):
    id: str
    batch_id: str
    kind: DraftKind = "memory"
    op: str
    target_id: str = ""
    # The formal memory's revision the proposal was made against; the night skips it when that changed.
    base_revision: int | None = None
    payload: dict[str, Any]
    event_refs: list[str] = Field(default_factory=list)
    agent_id: str
    space: str
    reason: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    night_id: str = ""

    @property
    def memory(self) -> Memory | None:
        return Memory.model_validate(self.payload) if self.kind == "memory" else None


def draft_for(batch_id: str, kind: DraftKind, op: str, doc_id: str, payload: dict[str, Any], *, target_id: str = "",
              base_revision: int | None = None, event_refs: Iterable[str] = (), agent_id: str, space: str,
              reason: str = "") -> Draft:
    return Draft(id=stable_id("draft", batch_id, kind, op, doc_id), batch_id=batch_id, kind=kind, op=op,
                 target_id=target_id, base_revision=base_revision, payload=payload, event_refs=list(event_refs),
                 agent_id=agent_id, space=space, reason=reason)


class DraftStore:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS drafts(
                 id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, kind TEXT NOT NULL, op TEXT NOT NULL,
                 target_id TEXT NOT NULL, space TEXT NOT NULL, agent_id TEXT NOT NULL, created_at TEXT NOT NULL,
                 night_id TEXT NOT NULL DEFAULT '', terms TEXT NOT NULL, json TEXT NOT NULL)""")
            self.db.execute("CREATE INDEX IF NOT EXISTS drafts_pending ON drafts(night_id, kind, space)")
            self.db.execute("CREATE INDEX IF NOT EXISTS drafts_target ON drafts(target_id)")
            # Every turn extracted into drafts, including the many that held nothing worth remembering:
            # Git does not know about them, so this is what keeps them from being extracted again.
            self.db.execute("""CREATE TABLE IF NOT EXISTS turns(
                 key TEXT PRIMARY KEY, batch_id TEXT NOT NULL, created_at TEXT NOT NULL,
                 night_id TEXT NOT NULL DEFAULT '')""")
            self.db.execute("CREATE INDEX IF NOT EXISTS turns_batch ON turns(batch_id)")

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def add(self, drafts: Iterable[Draft], turn_keys: Iterable[str] = (), batch_id: str = "") -> list[Draft]:
        """Store one batch and the turns it came from; a batch stored before is kept as it was."""
        rows = []
        for draft in drafts:
            memory = draft.memory
            words = terms(memory.searchable_text()) if memory is not None else []
            rows.append((draft.id, draft.batch_id, draft.kind, draft.op, draft.target_id, draft.space, draft.agent_id,
                         draft.created_at.isoformat(), draft.night_id, json.dumps(words, ensure_ascii=False),
                         draft.model_dump_json()))
        now = utcnow().isoformat()
        with self._lock, self.db:
            self.db.executemany("INSERT OR IGNORE INTO drafts(id,batch_id,kind,op,target_id,space,agent_id,created_at,"
                                "night_id,terms,json) VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)
            self.db.executemany("INSERT OR IGNORE INTO turns(key,batch_id,created_at) VALUES(?,?,?)",
                                [(key, batch_id, now) for key in turn_keys])
        return [Draft.model_validate_json(r[-1]) for r in rows]

    def has_batch(self, batch_id: str) -> bool:
        with self._lock:
            return (self.db.execute("SELECT 1 FROM turns WHERE batch_id=? LIMIT 1", (batch_id,)).fetchone() is not None
                    or self.db.execute("SELECT 1 FROM drafts WHERE batch_id=? LIMIT 1", (batch_id,)).fetchone() is not None)

    def turn_keys(self, pending_only: bool = False) -> set[str]:
        """Turns already extracted into drafts (pending_only: not yet handled by a night)."""
        sql = "SELECT key FROM turns" + (" WHERE night_id=''" if pending_only else "")
        with self._lock:
            return {r["key"] for r in self.db.execute(sql)}

    def _select(self, where: str, params: Iterable[Any]) -> list[Draft]:
        with self._lock:
            rows = self.db.execute(f"SELECT json FROM drafts WHERE {where} ORDER BY created_at, id", list(params)).fetchall()
        return [Draft.model_validate_json(r["json"]) for r in rows]

    def pending(self, spaces: list[str] | None = None, kind: DraftKind | None = None) -> list[Draft]:
        where, params = "night_id=''", []
        if kind:
            where += " AND kind=?"
            params.append(kind)
        if spaces is not None:
            if not spaces:
                return []
            where += f" AND space IN ({_marks(spaces)})"
            params.extend(spaces)
        return self._select(where, params)

    def latest(self, kind: DraftKind, spaces: list[str] | None = None) -> dict[str, dict[str, Any]]:
        """Pending entity / episode / relation drafts by document id, the newest version of each."""
        return {str(d.payload.get("id")): d.payload for d in self.pending(spaces, kind)}

    def memory(self, memory_id: str, spaces: list[str] | None = None) -> Memory | None:
        """The newest pending proposed state of one memory id."""
        found = [d for d in self.pending(spaces, "memory") if d.payload.get("id") == memory_id]
        return found[-1].memory if found else None

    def get(self, draft_id: str) -> Draft | None:
        found = self._select("id=?", [draft_id])
        return found[0] if found else None

    def corrections(self, memory_ids: Iterable[str]) -> dict[str, list[Draft]]:
        """Pending proposals that change each of these formal memories, oldest first."""
        ids = list(dict.fromkeys(memory_ids))
        if not ids:
            return {}
        ops = sorted(CORRECTION_OPS)
        found: dict[str, list[Draft]] = {}
        for draft in self._select(f"night_id='' AND kind='memory' AND target_id IN ({_marks(ids)}) "
                                  f"AND op IN ({_marks(ops)})", [*ids, *ops]):
            found.setdefault(draft.target_id, []).append(draft)
        return found

    def search(self, query: str, spaces: list[str], limit: int,
               score: Callable[[set[str]], float | None] | None = None,
               min_relevance: float = 0.18) -> list[tuple[Draft, float]]:
        """Pending memory drafts whose words carry the question, best first.

        `score(draft_terms)` is the recall gate's word test (None: not related); without it, plain word
        overlap. Drafts have no vectors yet, and they never enter word-rarity statistics."""
        wanted = set(terms(query))
        if not spaces or limit <= 0 or not wanted:
            return []
        ops = sorted(CONTENT_OPS)
        with self._lock:
            rows = self.db.execute(
                f"SELECT json, terms FROM drafts WHERE night_id='' AND kind='memory' "
                f"AND space IN ({_marks(spaces)}) AND op IN ({_marks(ops)})", [*spaces, *ops]).fetchall()
        scored: list[tuple[Draft, float]] = []
        for row in rows:
            words = set(json.loads(row["terms"]))
            value = score(words) if score is not None else relevance(wanted, words)
            if value is not None and value > 0 and (score is not None or value >= min_relevance):
                scored.append((Draft.model_validate_json(row["json"]), value))
        scored.sort(key=lambda pair: (-pair[1], -pair[0].created_at.timestamp(), pair[0].id))
        return scored[:limit]

    def cancel_user_drafts(self, memory_id: str) -> list[Draft]:
        """Withdraw the user's pending explicit proposals about one memory: an undo of what they did today."""
        drafts = [d for d in self.pending(None, "memory")
                  if d.op in USER_OPS and memory_id in (d.target_id, d.payload.get("id"))]
        self.settle([d.id for d in drafts], CANCELLED)
        return drafts

    def cancel_from_event(self, event_id: str) -> list[Draft]:
        """Withdraw pending drafts drawn from a turn the user deprecated."""
        prefix = f"{event_id}@"
        drafts = [d for d in self.pending() if any(ref.startswith(prefix) for ref in d.event_refs)]
        self.settle([d.id for d in drafts], CANCELLED)
        return drafts

    def settle(self, draft_ids: Iterable[str], night_id: str, turn_keys: Iterable[str] = ()) -> int:
        """Mark drafts (and the turns they came from) as handled by one night, or cancelled."""
        ids, keys = list(draft_ids), list(turn_keys)
        with self._lock, self.db:
            changed = self.db.execute(f"UPDATE drafts SET night_id=? WHERE night_id='' AND id IN ({_marks(ids)})",
                                      [night_id, *ids]).rowcount if ids else 0
            if keys:
                self.db.execute(f"UPDATE turns SET night_id=? WHERE night_id='' AND key IN ({_marks(keys)})",
                                [night_id, *keys])
        return changed

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self.db.execute("SELECT kind, COUNT(*) n FROM drafts WHERE night_id='' GROUP BY kind").fetchall()
            turns = self.db.execute("SELECT COUNT(*) n FROM turns WHERE night_id=''").fetchone()["n"]
        return {**{r["kind"]: r["n"] for r in rows}, "turns": turns}


def _marks(values: list[Any]) -> str:
    return ",".join("?" * len(values))

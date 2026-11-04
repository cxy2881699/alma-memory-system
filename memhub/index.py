from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .entities import normalize
from .models import Entity, EntityRelation, Episode, Memory, SourceEvent, iso_now
from .repository import GitMemoryRepository
from .text import fts_query, terms


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


SCHEMA_VERSION = "5"


def _marks(values: Iterable[Any]) -> str:
    return ",".join("?" for _ in values)


def processed_keys(repository: GitMemoryRepository) -> set[str]:
    keys: set[str] = set()
    for base in ("commits", "private_commits"):
        for path in (repository.root / base).glob("*.json"):
            try:
                keys.update(json.loads(path.read_text(encoding="utf-8")).get("event_refs", []))
            except (OSError, ValueError):
                continue
    return keys


def usable_previous(event: SourceEvent, candidates: Iterable[SourceEvent]) -> SourceEvent | None:
    """The newest earlier turn that may serve as extraction context for `event`."""
    for previous in candidates:
        if previous.project_id != event.project_id or previous.space != event.space:
            continue
        if previous.privacy_mode == "incognito":
            continue
        if event.privacy_mode == "normal" and previous.privacy_mode != "normal":
            # A local-only turn must never become context for normal (potentially
            # remote) extraction merely because both turns share a session.
            continue
        return previous
    return None


class LocalIndex:
    """Embedded SQLite index over the Git repository, used when Neo4j is unavailable (and in tests)."""

    graph = False

    def __init__(self, path: str | Path):
        self.path = ":memory:" if str(path) == ":memory:" else Path(path).expanduser().resolve()
        if self.path != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.fts = False
        if self._stored_schema_version() != SCHEMA_VERSION:
            # An index from another version is discarded; Hub.initialize() rebuilds it from Git.
            self._drop_schema()
        self._create_schema()
        self._set_metadata("schema_version", SCHEMA_VERSION)
        self.db.commit()

    def _stored_schema_version(self) -> str:
        try:
            row = self.db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
        except sqlite3.OperationalError:
            return ""
        return row["value"] if row else ""

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def _create_schema(self) -> None:
        for statement in (
            "CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
            """CREATE TABLE IF NOT EXISTS memories(
                 id TEXT PRIMARY KEY, space TEXT NOT NULL, status TEXT NOT NULL, layer TEXT NOT NULL,
                 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, terms TEXT NOT NULL, json TEXT NOT NULL)""",
            "CREATE INDEX IF NOT EXISTS memories_space_status ON memories(space,status)",
            """CREATE TABLE IF NOT EXISTS relations(
                 source_id TEXT NOT NULL, target_id TEXT NOT NULL, type TEXT NOT NULL,
                 PRIMARY KEY(source_id,target_id,type))""",
            "CREATE INDEX IF NOT EXISTS relations_target ON relations(target_id)",
            """CREATE TABLE IF NOT EXISTS entities(
                 id TEXT PRIMARY KEY, space TEXT NOT NULL, type TEXT NOT NULL, names TEXT NOT NULL, json TEXT NOT NULL)""",
            """CREATE TABLE IF NOT EXISTS about(
                 memory_id TEXT NOT NULL, entity_id TEXT NOT NULL, PRIMARY KEY(memory_id,entity_id))""",
            "CREATE INDEX IF NOT EXISTS about_entity ON about(entity_id)",
            "CREATE TABLE IF NOT EXISTS episodes(id TEXT PRIMARY KEY, space TEXT NOT NULL, json TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS entity_relations(id TEXT PRIMARY KEY, space TEXT NOT NULL, json TEXT NOT NULL)",
            """CREATE TABLE IF NOT EXISTS events(
                 key TEXT PRIMARY KEY, event_id TEXT NOT NULL, revision INTEGER NOT NULL,
                 agent_id TEXT NOT NULL, session_id TEXT NOT NULL, turn_index INTEGER NOT NULL,
                 space TEXT NOT NULL, occurred_at TEXT NOT NULL, processed INTEGER NOT NULL DEFAULT 0,
                 deprecated INTEGER NOT NULL DEFAULT 0, terms TEXT NOT NULL, json TEXT NOT NULL)""",
            "CREATE INDEX IF NOT EXISTS events_session ON events(agent_id,session_id,turn_index)",
            "CREATE INDEX IF NOT EXISTS events_id ON events(event_id)",
        ):
            self.db.execute(statement)
        try:
            self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(id UNINDEXED, terms)")
            self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS event_fts USING fts5(key UNINDEXED, terms)")
            self.fts = True
        except sqlite3.OperationalError:
            self.fts = False

    def _drop_schema(self) -> None:
        for table in ("memory_fts", "event_fts", "relations", "about", "entities", "episodes", "entity_relations", "events",
                      "memories", "metadata"):
            self.db.execute(f"DROP TABLE IF EXISTS {table}")

    # ------------------------------------------------------------------ metadata
    def get_metadata(self) -> dict[str, str]:
        with self._lock:
            return {r["key"]: r["value"] for r in self.db.execute("SELECT key,value FROM metadata")}

    def _set_metadata(self, key: str, value: Any) -> None:
        self.db.execute("INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

    @property
    def generation(self) -> str:
        return self.get_metadata().get("index_generation", "")

    @property
    def watermark(self) -> str:
        return self.get_metadata().get("repository_head", "")

    def set_watermark(self, head: str) -> None:
        with self._lock, self.db:
            self._set_metadata("repository_head", head)

    def rebuild(self, repository: GitMemoryRepository) -> str:
        memories = repository.list_memories()
        events = repository.list_events()
        deprecated = repository.deprecated_events()
        processed = processed_keys(repository)
        generation = f"idx_{uuid.uuid4().hex[:16]}"
        with self._lock, self.db:
            self._drop_schema()
            self._create_schema()
            self._set_metadata("schema_version", SCHEMA_VERSION)
            self._set_metadata("index_generation", generation)
            self._set_metadata("created_at", iso_now())
            self._set_metadata("repository_head", repository.head())
            for event in events:
                self._upsert_event(event, processed=event.key in processed, deprecated=event.event_id in deprecated)
            for entity in repository.list_entities():
                self._upsert_entity(entity)
            for memory in memories:
                self._upsert_memory(memory)
            for episode in repository.list_episodes():
                self._upsert_doc("episodes", episode)
            for relation in repository.list_relations():
                self._upsert_doc("entity_relations", relation)
        return generation

    # ------------------------------------------------------------------ episodes and entity relations
    def _upsert_doc(self, table: str, doc) -> None:
        self.db.execute(f"INSERT INTO {table}(id,space,json) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET "
                        "space=excluded.space,json=excluded.json", (doc.id, doc.space, _json(doc.model_dump(mode="json"))))

    def _docs(self, table: str, model, spaces: list[str] | None) -> list:
        if spaces == []:
            return []
        sql, params = f"SELECT json FROM {table}", []
        if spaces is not None:
            sql += f" WHERE space IN ({_marks(spaces)})"
            params = spaces
        with self._lock:
            return [model.model_validate_json(r["json"]) for r in self.db.execute(sql, params).fetchall()]

    def upsert_episode(self, episode: Episode) -> None:
        with self._lock, self.db:
            self._upsert_doc("episodes", episode)

    def upsert_relation(self, relation: EntityRelation) -> None:
        with self._lock, self.db:
            self._upsert_doc("entity_relations", relation)

    def episodes_in(self, spaces: list[str] | None) -> list[Episode]:
        return self._docs("episodes", Episode, spaces)

    def relations_in(self, spaces: list[str] | None) -> list[EntityRelation]:
        return self._docs("entity_relations", EntityRelation, spaces)

    def memories_in_range(self, start: str, end: str, spaces: list[str], statuses: list[str]) -> list[Memory]:
        if not spaces or not statuses:
            return []
        with self._lock:
            rows = self.db.execute(
                f"SELECT json FROM memories WHERE created_at>=? AND created_at<? AND space IN ({_marks(spaces)}) "
                f"AND status IN ({_marks(statuses)}) ORDER BY created_at", [start, end, *spaces, *statuses]).fetchall()
        return [Memory.model_validate_json(r["json"]) for r in rows]

    # ------------------------------------------------------------------ entities
    def _upsert_entity(self, entity: Entity) -> None:
        self.db.execute(
            "INSERT INTO entities(id,space,type,names,json) VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "space=excluded.space,type=excluded.type,names=excluded.names,json=excluded.json",
            (entity.id, entity.space, entity.type, _json([normalize(n) for n in entity.names()]),
             _json(entity.model_dump(mode="json"))),
        )

    def upsert_entity(self, entity: Entity) -> None:
        with self._lock, self.db:
            self._upsert_entity(entity)

    def entities_in(self, spaces: list[str]) -> list[Entity]:
        if not spaces:
            return []
        with self._lock:
            rows = self.db.execute(f"SELECT json FROM entities WHERE space IN ({_marks(spaces)})", spaces).fetchall()
        return [Entity.model_validate_json(r["json"]) for r in rows]

    def find_entities(self, names: list[str], spaces: list[str]) -> list[Entity]:
        wanted = {normalize(n) for n in names}
        return [e for e in self.entities_in(spaces) if wanted & {normalize(n) for n in e.names()}]

    def memories_about(self, entity_ids: list[str], spaces: list[str], statuses: list[str], limit: int = 50) -> list[dict[str, Any]]:
        """Memories linked to the entities, with how many of the entities each is about."""
        if not entity_ids or not spaces or not statuses:
            return []
        with self._lock:
            rows = self.db.execute(
                f"""SELECT m.json, COUNT(*) n FROM about a JOIN memories m ON m.id=a.memory_id
                    WHERE a.entity_id IN ({_marks(entity_ids)}) AND m.space IN ({_marks(spaces)})
                      AND m.status IN ({_marks(statuses)})
                    GROUP BY m.id ORDER BY n DESC, m.updated_at DESC LIMIT ?""",
                [*entity_ids, *spaces, *statuses, limit],
            ).fetchall()
        return [{"memory": Memory.model_validate_json(r["json"]), "entities": r["n"]} for r in rows]

    # ------------------------------------------------------------------ memories
    def _upsert_memory(self, memory: Memory) -> None:
        memory_terms = terms(memory.searchable_text())
        self.db.execute(
            """INSERT INTO memories(id,space,status,layer,created_at,updated_at,terms,json) VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET space=excluded.space,status=excluded.status,layer=excluded.layer,
                 created_at=excluded.created_at,updated_at=excluded.updated_at,terms=excluded.terms,json=excluded.json""",
            (memory.id, memory.space, memory.status.value, memory.layer, memory.created_at.isoformat(), memory.updated_at.isoformat(),
             _json(memory_terms), _json(memory.model_dump(mode="json"))),
        )
        if self.fts:
            self.db.execute("DELETE FROM memory_fts WHERE id=?", (memory.id,))
            self.db.execute("INSERT INTO memory_fts(id,terms) VALUES(?,?)", (memory.id, " ".join(memory_terms)))
        self.db.execute("DELETE FROM relations WHERE source_id=?", (memory.id,))
        rows = {(memory.id, r.target_id, r.type) for r in memory.relations}
        rows |= {(memory.id, source, "derived_from") for source in memory.derived_from}
        self.db.executemany("INSERT OR IGNORE INTO relations(source_id,target_id,type) VALUES(?,?,?)", rows)
        self.db.execute("DELETE FROM about WHERE memory_id=?", (memory.id,))
        self.db.executemany("INSERT OR IGNORE INTO about(memory_id,entity_id) VALUES(?,?)", [(memory.id, e) for e in memory.entities])

    def upsert_memory(self, memory: Memory) -> None:
        with self._lock, self.db:
            self._upsert_memory(memory)

    def memory_candidates(self, query_terms: list[str], spaces: list[str], statuses: list[str], limit: int = 200) -> list[dict[str, Any]]:
        """Space/status-filtered memories sharing at least one term with the query."""
        if not spaces or not statuses or not query_terms:
            return []
        params: list[Any] = [*spaces, *statuses]
        where = f"m.space IN ({_marks(spaces)}) AND m.status IN ({_marks(statuses)})"
        with self._lock:
            if self.fts:
                try:
                    rows = self.db.execute(
                        f"""SELECT m.json, m.terms FROM memory_fts f JOIN memories m ON m.id=f.id
                            WHERE memory_fts MATCH ? AND {where} ORDER BY bm25(memory_fts) LIMIT ?""",
                        [fts_query(query_terms), *params, limit],
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = None
                if rows is not None:
                    return [{"memory": Memory.model_validate_json(r["json"]), "terms": set(json.loads(r["terms"]))} for r in rows]
            rows = self.db.execute(f"SELECT m.json, m.terms FROM memories m WHERE {where}", params).fetchall()
        wanted = set(query_terms)
        result = []
        for row in rows:
            row_terms = set(json.loads(row["terms"]))
            if row_terms & wanted:
                result.append({"memory": Memory.model_validate_json(row["json"]), "terms": row_terms})
        return result[:limit]

    def recallable_memories(self, spaces: list[str] | None, statuses: list[str]) -> list[Memory]:
        """Memories in the given spaces (all spaces when None) with one of the statuses."""
        if spaces == [] or not statuses:
            return []
        where, params = f"status IN ({_marks(statuses)})", list(statuses)
        if spaces is not None:
            where += f" AND space IN ({_marks(spaces)})"
            params += spaces
        with self._lock:
            rows = self.db.execute(f"SELECT json FROM memories WHERE {where}", params).fetchall()
        return [Memory.model_validate_json(r["json"]) for r in rows]

    def memories_updated_since(self, since: str, statuses: list[str]) -> list[Memory]:
        with self._lock:
            rows = self.db.execute(
                f"SELECT json FROM memories WHERE updated_at>? AND status IN ({_marks(statuses)}) ORDER BY updated_at",
                [since, *statuses],
            ).fetchall()
        return [Memory.model_validate_json(r["json"]) for r in rows]

    def status_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self.db.execute("SELECT status, COUNT(*) n FROM memories GROUP BY status").fetchall()
            unprocessed = self.db.execute("SELECT COUNT(*) n FROM events WHERE processed=0 AND deprecated=0").fetchone()["n"]
        counts = {r["status"]: r["n"] for r in rows}
        counts["_unprocessed_turns"] = unprocessed
        return counts

    def dependents(self, memory_id: str) -> list[str]:
        with self._lock:
            rows = self.db.execute("SELECT DISTINCT source_id FROM relations WHERE target_id=? AND type='derived_from'", (memory_id,)).fetchall()
        return [r["source_id"] for r in rows]

    def memories_citing_event(self, event_id: str) -> list[Memory]:
        with self._lock:
            rows = self.db.execute("SELECT json FROM memories WHERE json LIKE ?", (f'%"event_id":"{event_id}"%',)).fetchall()
        return [m for m in (Memory.model_validate_json(r["json"]) for r in rows) if event_id in m.event_ids()]

    # ------------------------------------------------------------------ raw turns
    def _upsert_event(self, event: SourceEvent, processed: bool = False, deprecated: bool = False) -> None:
        event_terms = terms(f"{event.user_text}\n{event.assistant_text[:4000]}")
        self.db.execute(
            """INSERT INTO events(key,event_id,revision,agent_id,session_id,turn_index,space,occurred_at,processed,deprecated,terms,json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET space=excluded.space,json=excluded.json,terms=excluded.terms,
                 processed=MAX(events.processed,excluded.processed),deprecated=excluded.deprecated""",
            (event.key, event.event_id, event.revision, event.agent_id, event.session_id, event.turn_index, event.space,
             event.occurred_at.isoformat(), int(processed), int(deprecated), _json(event_terms), _json(event.model_dump(mode="json"))),
        )
        if self.fts:
            self.db.execute("DELETE FROM event_fts WHERE key=?", (event.key,))
            self.db.execute("INSERT INTO event_fts(key,terms) VALUES(?,?)", (event.key, " ".join(event_terms)))

    def upsert_event(self, event: SourceEvent, processed: bool = False) -> None:
        with self._lock, self.db:
            self._upsert_event(event, processed=processed)

    def recent_events(self, limit: int = 50, agent_id: str = "") -> list[dict[str, Any]]:
        sql, params = "SELECT json, processed, deprecated FROM events", []
        if agent_id:
            sql += " WHERE agent_id=?"
            params.append(agent_id)
        with self._lock:
            rows = self.db.execute(sql + " ORDER BY occurred_at DESC LIMIT ?", [*params, limit]).fetchall()
        return [{"event": SourceEvent.model_validate_json(r["json"]), "processed": bool(r["processed"]),
                 "deprecated": bool(r["deprecated"])} for r in rows]

    def mark_event_processed(self, key: str) -> None:
        with self._lock, self.db:
            self.db.execute("UPDATE events SET processed=1 WHERE key=?", (key,))

    def mark_event_deprecated(self, event_id: str) -> None:
        with self._lock, self.db:
            self.db.execute("UPDATE events SET deprecated=1 WHERE event_id=?", (event_id,))

    def get_event(self, event_id: str, revision: int | None = None,
                  spaces: list[str] | None = None) -> SourceEvent | None:
        sql, params = "SELECT json FROM events WHERE event_id=?", [event_id]
        if revision is not None:
            sql += " AND revision=?"
            params.append(revision)
        if spaces is not None:
            if not spaces:
                return None
            # Recall is a security boundary: never resurrect deprecated raw turns,
            # even when an otherwise visible memory still cites them.
            sql += f" AND deprecated=0 AND space IN ({_marks(spaces)})"
            params.extend(spaces)
        with self._lock:
            row = self.db.execute(sql + " ORDER BY revision DESC LIMIT 1", params).fetchone()
        return SourceEvent.model_validate_json(row["json"]) if row else None

    def previous_event(self, event: SourceEvent) -> SourceEvent | None:
        with self._lock:
            rows = self.db.execute(
                "SELECT json FROM events WHERE agent_id=? AND session_id=? AND turn_index<? AND space=? AND deprecated=0 "
                "ORDER BY turn_index DESC, revision DESC",
                (event.agent_id, event.session_id, event.turn_index, event.space),
            ).fetchall()
        return usable_previous(event, (SourceEvent.model_validate_json(r["json"]) for r in rows))

    def event_candidates(self, query_terms: list[str], spaces: list[str], unprocessed_only: bool, limit: int = 50) -> list[dict[str, Any]]:
        if not spaces or not query_terms:
            return []
        where = f"e.space IN ({_marks(spaces)}) AND e.deprecated=0" + (" AND e.processed=0" if unprocessed_only else "")
        with self._lock:
            if self.fts:
                try:
                    rows = self.db.execute(
                        f"""SELECT e.json, e.terms FROM event_fts f JOIN events e ON e.key=f.key
                            WHERE event_fts MATCH ? AND {where} ORDER BY bm25(event_fts) LIMIT ?""",
                        [fts_query(query_terms), *spaces, limit],
                    ).fetchall()
                    return [{"event": SourceEvent.model_validate_json(r["json"]), "terms": set(json.loads(r["terms"]))} for r in rows]
                except sqlite3.OperationalError:
                    pass
            rows = self.db.execute(f"SELECT e.json, e.terms FROM events e WHERE {where} ORDER BY occurred_at DESC LIMIT 500", spaces).fetchall()
        wanted = set(query_terms)
        return [
            {"event": SourceEvent.model_validate_json(r["json"]), "terms": t}
            for r in rows if (t := set(json.loads(r["terms"]))) & wanted
        ][:limit]

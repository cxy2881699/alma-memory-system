from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .entities import normalize
from .models import RECALLABLE, Entity, EntityRelation, Episode, Memory, SourceEvent, iso_now
from .repository import GitMemoryRepository
from .text import add_words, fts_query, terms


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


SCHEMA_VERSION = "7"  # 7: categories and their taxonomy
# How far up the category tree a name may lead: 阿莫西林 → 青霉素类 → 抗生素 → 药物.
MAX_TAXONOMY_HOPS = 3


def category_names(memory: Memory) -> list[str]:
    return [*memory.categories, *memory.category_members]


def taxonomy_rows(memory: Memory) -> list[tuple[str, str]]:
    """IS_A edges this memory vouches for; a retired memory vouches for none."""
    return memory.taxonomy_edges() if memory.status in RECALLABLE else []


def closest_categories(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """One row per memory, the one fewest steps away and then most specific; closest memories first."""
    best: dict[str, dict[str, Any]] = {}
    for row in rows:
        current = best.get(row["memory"].id)
        if current is None or (row["hops"], row["rank"]) < (current["hops"], current["rank"]):
            best[row["memory"].id] = row
    ranked = sorted(best.values(), key=lambda r: (r["hops"], r["rank"], -r["memory"].updated_at.timestamp()))
    return ranked[:limit]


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


def _latest_turns(events, limit: int) -> list[SourceEvent]:
    """One revision per turn (the first seen is the newest), at most `limit` turns."""
    out: dict[int, SourceEvent] = {}
    for event in events:
        out.setdefault(event.turn_index, event)
        if len(out) >= limit:
            break
    return list(out.values())


def usable_context(event: SourceEvent, candidates: Iterable[SourceEvent], limit: int) -> list[SourceEvent]:
    """Earlier turns (newest first, one per turn) that may serve as extraction context for `event`."""
    found: list[SourceEvent] = []
    seen: set[str] = set()
    for previous in candidates:
        if previous.event_id in seen:
            continue  # candidates come newest revision first
        seen.add(previous.event_id)
        if previous.project_id != event.project_id or previous.space != event.space:
            continue
        if previous.privacy_mode == "incognito":
            continue
        if event.privacy_mode == "normal" and previous.privacy_mode != "normal":
            # A local-only turn must never become context for normal (potentially
            # remote) extraction merely because both turns share a session.
            continue
        found.append(previous)
        if len(found) >= limit:
            break
    return found


def usable_previous(event: SourceEvent, candidates: Iterable[SourceEvent]) -> SourceEvent | None:
    """The newest earlier turn that may serve as extraction context for `event`."""
    found = usable_context(event, candidates, 1)
    return found[0] if found else None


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
            # rank 0 is the memory's most specific category.
            """CREATE TABLE IF NOT EXISTS memory_categories(
                 memory_id TEXT NOT NULL, name TEXT NOT NULL, rank INTEGER NOT NULL, PRIMARY KEY(memory_id,name))""",
            "CREATE INDEX IF NOT EXISTS memory_categories_name ON memory_categories(name)",
            # narrower IS_A broader, as stated by one recallable memory in one space.
            """CREATE TABLE IF NOT EXISTS taxonomy(
                 memory_id TEXT NOT NULL, space TEXT NOT NULL, narrower TEXT NOT NULL, broader TEXT NOT NULL,
                 PRIMARY KEY(memory_id,narrower,broader))""",
            "CREATE INDEX IF NOT EXISTS taxonomy_narrower ON taxonomy(narrower)",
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
        for table in ("memory_fts", "event_fts", "relations", "about", "memory_categories", "taxonomy", "entities", "episodes", "entity_relations", "events",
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
            entities = repository.list_entities()
            # Names first: events and memories are tokenised with them already in the dictionary.
            add_words(name for entity in entities for name in entity.names())
            add_words(name for memory in memories for name in category_names(memory))
            for event in events:
                self._upsert_event(event, processed=event.key in processed, deprecated=event.event_id in deprecated)
            for entity in entities:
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
        add_words(entity.names())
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
        add_words(category_names(memory))
        self.db.execute("DELETE FROM memory_categories WHERE memory_id=?", (memory.id,))
        self.db.executemany("INSERT OR IGNORE INTO memory_categories(memory_id,name,rank) VALUES(?,?,?)",
                            [(memory.id, name, rank) for rank, name in enumerate(memory.categories)])
        self.db.execute("DELETE FROM taxonomy WHERE memory_id=?", (memory.id,))
        self.db.executemany("INSERT OR IGNORE INTO taxonomy(memory_id,space,narrower,broader) VALUES(?,?,?,?)",
                            [(memory.id, memory.space, a, b) for a, b in taxonomy_rows(memory)])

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

    # ------------------------------------------------------------------ categories
    def categories_in(self, spaces: list[str], statuses: list[str]) -> dict[str, int]:
        """Category name -> how many of the visible memories are in it."""
        if not spaces or not statuses:
            return {}
        with self._lock:
            rows = self.db.execute(
                f"SELECT c.name, COUNT(*) n FROM memory_categories c JOIN memories m ON m.id=c.memory_id "
                f"WHERE m.space IN ({_marks(spaces)}) AND m.status IN ({_marks(statuses)}) GROUP BY c.name",
                [*spaces, *statuses]).fetchall()
        return {r[0]: r[1] for r in rows}

    def taxonomy_names(self, spaces: list[str]) -> set[str]:
        """Every name on either side of an IS_A edge in these spaces: members (阿莫西林) and the categories above them."""
        if not spaces:
            return set()
        with self._lock:
            rows = self.db.execute(f"SELECT narrower, broader FROM taxonomy WHERE space IN ({_marks(spaces)})", spaces).fetchall()
        return {name for row in rows for name in row}

    def broader(self, names: list[str], spaces: list[str]) -> dict[str, int]:
        """The names and every category above them, with the fewest IS_A steps to reach each."""
        reached = {n: 0 for n in names}
        frontier = list(reached)
        with self._lock:
            for hops in range(1, MAX_TAXONOMY_HOPS + 1):
                if not frontier or not spaces:
                    break
                rows = self.db.execute(
                    f"SELECT DISTINCT broader FROM taxonomy WHERE narrower IN ({_marks(frontier)}) "
                    f"AND space IN ({_marks(spaces)})", [*frontier, *spaces]).fetchall()
                frontier = [r[0] for r in rows if r[0] not in reached]
                reached.update({name: hops for name in frontier})
        return reached

    def memories_in_categories(self, names: list[str], spaces: list[str], statuses: list[str],
                               limit: int = 50) -> list[dict[str, Any]]:
        """Memories in the named categories or any category above them, closest first.

        "阿莫西林" reaches a memory filed under 青霉素类 when some memory said 阿莫西林 IS_A 青霉素类."""
        if not names or not spaces or not statuses:
            return []
        reached = self.broader(list(dict.fromkeys(normalize(n) for n in names)), spaces)
        with self._lock:
            rows = self.db.execute(
                f"SELECT m.json, c.name, c.rank FROM memory_categories c JOIN memories m ON m.id=c.memory_id "
                f"WHERE c.name IN ({_marks(reached)}) AND m.space IN ({_marks(spaces)}) "
                f"AND m.status IN ({_marks(statuses)})", [*reached, *spaces, *statuses]).fetchall()
        return closest_categories(
            [{"memory": Memory.model_validate_json(r["json"]), "category": r["name"], "rank": r["rank"],
              "hops": reached[r["name"]]} for r in rows], limit)

    def entity_counts(self, statuses: list[str]) -> tuple[int, dict[str, int]]:
        """(memories with one of the statuses, how many of them each entity is about)."""
        if not statuses:
            return 0, {}
        with self._lock:
            total = self.db.execute(f"SELECT COUNT(*) FROM memories WHERE status IN ({_marks(statuses)})", statuses).fetchone()[0]
            rows = self.db.execute(
                f"SELECT a.entity_id, COUNT(*) n FROM about a JOIN memories m ON m.id=a.memory_id "
                f"WHERE m.status IN ({_marks(statuses)}) GROUP BY a.entity_id", statuses).fetchall()
        return total, {r[0]: r[1] for r in rows}

    def term_fingerprint(self) -> tuple:
        """Changes whenever a memory or a turn is written, so cached word rarity knows to recount."""
        with self._lock:
            row = self.db.execute("SELECT (SELECT COUNT(*) FROM memories), (SELECT MAX(updated_at) FROM memories), "
                                  "(SELECT COUNT(*) FROM events WHERE deprecated=0), (SELECT COUNT(*) FROM events)").fetchone()
        return (self.generation, *row)

    def term_documents(self, statuses: list[str], known: dict[str, set[str]] | None = None
                       ) -> tuple[list[set[str]], dict[str, set[str]]]:
        """(memory term sets, user-turn term sets by event key): the corpus for word rarity.

        Only the latest revision of each turn counts. Turns already in `known` are reused, so a new
        turn costs one tokenisation instead of re-reading every turn's JSON."""
        if not statuses:
            return [], {}
        known = known or {}
        with self._lock:
            memories = self.db.execute(f"SELECT terms FROM memories WHERE status IN ({_marks(statuses)})", statuses).fetchall()
            keys = [r["key"] for r in self.db.execute(
                "SELECT key FROM events e WHERE deprecated=0 AND revision="
                "(SELECT MAX(revision) FROM events WHERE event_id=e.event_id)")]
            missing = [k for k in keys if k not in known]
            rows = self.db.execute(f"SELECT key, json FROM events WHERE key IN ({_marks(missing)})", missing).fetchall() \
                if missing else []
        fresh = {r["key"]: set(terms(SourceEvent.model_validate_json(r["json"]).user_text)) for r in rows}
        turns = {k: known[k] if k in known else fresh.get(k, set()) for k in keys}
        return [set(json.loads(r["terms"])) for r in memories], {k: t for k, t in turns.items() if t}

    def count_recallable_memories(self, spaces: list[str] | None, statuses: list[str]) -> int:
        if spaces == [] or not statuses:
            return 0
        where, params = f"status IN ({_marks(statuses)})", list(statuses)
        if spaces is not None:
            where += f" AND space IN ({_marks(spaces)})"
            params += spaces
        with self._lock:
            return int(self.db.execute(f"SELECT COUNT(*) FROM memories WHERE {where}", params).fetchone()[0])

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

    def recallable_memories_with_scenes(self, spaces: list[str] | None, statuses: list[str]) -> list[Memory]:
        """Only recallable memories that carry a non-empty `applies_when` scene."""
        if spaces == [] or not statuses:
            return []
        where, params = f"status IN ({_marks(statuses)}) AND json NOT LIKE '%\"applies_when\":\"\"%'", list(statuses)
        if spaces is not None:
            where += f" AND space IN ({_marks(spaces)})"
            params += spaces
        with self._lock:
            rows = self.db.execute(f"SELECT json FROM memories WHERE {where}", params).fetchall()
        return [m for r in rows if (m := Memory.model_validate_json(r["json"])).applies_when]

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

    def previous_events(self, event: SourceEvent, limit: int) -> list[SourceEvent]:
        """Up to `limit` earlier turns of the same session usable as extraction context, newest first."""
        with self._lock:
            rows = self.db.execute(
                "SELECT json FROM events WHERE agent_id=? AND session_id=? AND turn_index<? AND space=? AND deprecated=0 "
                "ORDER BY turn_index DESC, revision DESC LIMIT ?",
                (event.agent_id, event.session_id, event.turn_index, event.space, limit * 4),
            ).fetchall()
        return usable_context(event, (SourceEvent.model_validate_json(r["json"]) for r in rows), limit)

    def recent_session_events(self, agent_id: str, session_id: str, spaces: list[str], limit: int = 2) -> list[SourceEvent]:
        """The session's latest captured turns the caller may read, newest first."""
        if not session_id or not spaces:
            return []
        with self._lock:
            rows = self.db.execute(
                f"SELECT json FROM events WHERE agent_id=? AND session_id=? AND space IN ({_marks(spaces)}) AND deprecated=0 "
                "ORDER BY turn_index DESC, revision DESC LIMIT ?",
                (agent_id, session_id, *spaces, limit * 3),
            ).fetchall()
        return _latest_turns((SourceEvent.model_validate_json(r["json"]) for r in rows), limit)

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

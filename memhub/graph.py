"""Neo4j working store: the graph, vector and full-text indexes that extraction and recall read.

Git remains the complete archive. Everything here is rebuilt from it; vectors come back from the
embedding cache, so a rebuild makes no model calls.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from .entities import normalize
from .index import (MAX_TAXONOMY_HOPS, _json, _latest_turns, category_names, closest_categories, processed_keys,
                    taxonomy_rows, usable_context, usable_previous)
from .models import Entity, EntityRelation, Episode, Memory, SourceEvent, content_hash, iso_now
from .repository import GitMemoryRepository
from .text import add_words, terms

# Bump when what is stored in Neo4j changes; an older graph is then rebuilt from Git on start.
SCHEMA_VERSION = "4"  # 4: categories and their taxonomy

SCHEMA = (
    "CREATE CONSTRAINT memory_id IF NOT EXISTS FOR (n:Memory) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT event_key IF NOT EXISTS FOR (n:Event) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT entity_id IF NOT EXISTS FOR (n:Entity) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT episode_id IF NOT EXISTS FOR (n:Episode) REQUIRE n.id IS UNIQUE",
    "CREATE INDEX memory_created IF NOT EXISTS FOR (n:Memory) ON (n.created_at)",
    "CREATE INDEX memory_space_status IF NOT EXISTS FOR (n:Memory) ON (n.space, n.status)",
    "CREATE INDEX event_id IF NOT EXISTS FOR (n:Event) ON (n.event_id)",
    "CREATE INDEX event_session IF NOT EXISTS FOR (n:Event) ON (n.agent_id, n.session_id)",
    "CREATE INDEX entity_space IF NOT EXISTS FOR (n:Entity) ON (n.space)",
    "CREATE CONSTRAINT category_name IF NOT EXISTS FOR (n:Category) REQUIRE n.name IS UNIQUE",
    "CREATE INDEX is_a_memory IF NOT EXISTS FOR ()-[r:IS_A]-() ON (r.memory_id)",
    # Terms are pre-tokenised by text.terms (Latin words + jieba words), so whitespace analysis keeps
    # lexical scores identical to the embedded fallback index.
    "CREATE FULLTEXT INDEX memory_terms IF NOT EXISTS FOR (n:Memory) ON EACH [n.terms] "
    "OPTIONS {indexConfig: {`fulltext.analyzer`: 'whitespace'}}",
    "CREATE FULLTEXT INDEX event_terms IF NOT EXISTS FOR (n:Event) ON EACH [n.terms] "
    "OPTIONS {indexConfig: {`fulltext.analyzer`: 'whitespace'}}",
)

# Turns of one session form a NEXT chain: the conversation's own timeline.
LINK_SESSIONS = """
MATCH (e:Event)
WITH e.agent_id AS agent, e.session_id AS session, e ORDER BY e.turn_index, e.revision
WITH agent, session, collect(e) AS turns
UNWIND range(0, size(turns) - 2) AS i
WITH turns[i] AS a, turns[i + 1] AS b
MERGE (a)-[:NEXT]->(b)
"""

LINK_PREVIOUS_TURN = """
MATCH (e:Event {key: $key})
MATCH (p:Event {agent_id: e.agent_id, session_id: e.session_id}) WHERE p.turn_index < e.turn_index
WITH e, p ORDER BY p.turn_index DESC, p.revision DESC LIMIT 1
MERGE (p)-[:NEXT]->(e)
"""

UPSERT_EPISODES = """
UNWIND $rows AS row
MERGE (p:Episode {id: row.id})
SET p.space = row.space, p.status = row.status, p.started_at = row.started_at, p.updated_at = row.updated_at,
    p.title = row.title, p.json = row.json
WITH p, row
CALL (p) { MATCH (p)-[r:INCLUDES|LEARNED|ABOUT]->() DELETE r }
CALL (p) { MATCH ()-[r:PRECEDES]->(p) DELETE r }
CALL (p, row) { UNWIND row.steps AS s MATCH (e:Event {key: s.key}) MERGE (p)-[:INCLUDES {order: s.order, kind: s.kind}]->(e) }
CALL (p, row) { UNWIND row.memories AS id MATCH (m:Memory {id: id}) MERGE (p)-[:LEARNED]->(m) }
CALL (p, row) { UNWIND row.entities AS id MATCH (n:Entity {id: id}) MERGE (p)-[:ABOUT]->(n) }
CALL (p, row) { MATCH (q:Episode {id: row.follows}) MERGE (q)-[:PRECEDES]->(p) }
"""

UPSERT_RELATIONS = """
UNWIND $rows AS row
MATCH (a:Entity {id: row.subject}), (b:Entity {id: row.object})
MERGE (a)-[r:RELATES {id: row.id}]->(b)
SET r.predicate = row.predicate, r.status = row.status, r.valid_from = row.valid_from, r.valid_to = row.valid_to,
    r.space = row.space, r.json = row.json
"""

UPSERT_MEMORIES = """
UNWIND $rows AS row
MERGE (m:Memory {id: row.id})
SET m.embedding = CASE WHEN m.text_hash = row.text_hash THEN m.embedding ELSE null END
SET m.space = row.space, m.status = row.status, m.layer = row.layer, m.created_at = row.created_at, m.updated_at = row.updated_at,
    m.terms = row.terms, m.text_hash = row.text_hash, m.json = row.json, m.embedding_policy = row.embedding_policy
WITH m, row
CALL (m) { MATCH (m)-[r:REL|ABOUT|SUPPORTED_BY]->() DELETE r }
CALL (m, row) { UNWIND row.memories AS t MERGE (x:Memory {id: t.id}) MERGE (m)-[:REL {type: t.type}]->(x) }
CALL (m, row) { UNWIND row.events AS k MATCH (e:Event {key: k}) MERGE (m)-[:SUPPORTED_BY]->(e) }
CALL (m, row) { UNWIND row.entities AS id MATCH (n:Entity {id: id}) MERGE (m)-[:ABOUT]->(n) }
CALL (m) { MATCH (m)-[r:IN_CATEGORY]->() DELETE r }
CALL (m, row) { UNWIND row.categories AS c MERGE (n:Category {name: c.name}) MERGE (m)-[:IN_CATEGORY {rank: c.rank}]->(n) }
CALL (m) { MATCH ()-[r:IS_A {memory_id: m.id}]->() DELETE r }
CALL (m, row) { UNWIND row.taxonomy AS t MERGE (a:Category {name: t.narrower}) MERGE (b:Category {name: t.broader})
                MERGE (a)-[:IS_A {memory_id: m.id, space: m.space}]->(b) }
"""

# Categories are shared by name; an IS_A edge is one memory's word for it, so it goes when that memory does.
MEMORIES_IN_CATEGORIES = f"""
MATCH (start:Category) WHERE start.name IN $names
MATCH path = (start)-[:IS_A*0..{MAX_TAXONOMY_HOPS}]->(c:Category)
WHERE all(r IN relationships(path) WHERE r.space IN $spaces)
WITH c, min(length(path)) AS hops
MATCH (m:Memory)-[r:IN_CATEGORY]->(c) WHERE m.space IN $spaces AND m.status IN $statuses
RETURN m.json AS json, c.name AS category, r.rank AS rank, hops
"""

UPSERT_EVENTS = """
UNWIND $rows AS row
MERGE (e:Event {key: row.key})
SET e.event_id = row.event_id, e.revision = row.revision, e.agent_id = row.agent_id, e.session_id = row.session_id,
    e.turn_index = row.turn_index, e.space = row.space, e.occurred_at = row.occurred_at, e.terms = row.terms,
    e.json = row.json, e.deprecated = row.deprecated, e.processed = coalesce(e.processed, false) OR row.processed
"""

UPSERT_ENTITIES = """
UNWIND $rows AS row
MERGE (n:Entity {id: row.id})
SET n.space = row.space, n.type = row.type, n.names = row.names, n.json = row.json
"""


def _lucene(query_terms: list[str]) -> str:
    return " OR ".join('"' + t.replace("\\", "\\\\").replace('"', '\\"') + '"' for t in query_terms[:64])


def _memory_row(memory: Memory) -> dict[str, Any]:
    text = memory.searchable_text()
    targets = {(r.target_id, r.type) for r in memory.relations if r.target_id.startswith("mem_")}
    targets |= {(source, "derived_from") for source in memory.derived_from}
    # Private memories behave as "local" unless the folder explicitly opted into remote embedding:
    # index the effective policy so backfill can skip them without loading every memory body.
    policy = memory.embedding_policy
    if policy == "inherit" and not memory.sync_remote:
        policy = "local"
    return {
        "id": memory.id, "space": memory.space, "status": memory.status.value, "layer": memory.layer,
        "created_at": memory.created_at.isoformat(), "updated_at": memory.updated_at.isoformat(),
        # The scene is part of the hash: a new scene clears the vector, and backfill then embeds both.
        "terms": " ".join(terms(text)), "embedding_policy": policy,
        "text_hash": content_hash([text, memory.applies_when] if memory.applies_when else text),
        "json": _json(memory.model_dump(mode="json")),
        "memories": [{"id": t, "type": kind} for t, kind in sorted(targets)],
        "events": sorted({f"{e.event_id}@{e.revision}" for e in memory.evidence if e.role != "memory"}),
        "entities": memory.entities,
        "categories": [{"name": name, "rank": rank} for rank, name in enumerate(memory.categories)],
        "taxonomy": [{"narrower": a, "broader": b} for a, b in taxonomy_rows(memory)],
    }


def _event_row(event: SourceEvent, processed: bool, deprecated: bool) -> dict[str, Any]:
    return {
        "key": event.key, "event_id": event.event_id, "revision": event.revision, "agent_id": event.agent_id,
        "session_id": event.session_id, "turn_index": event.turn_index, "space": event.space,
        "occurred_at": event.occurred_at.isoformat(), "terms": " ".join(terms(f"{event.user_text}\n{event.assistant_text[:4000]}")),
        "json": _json(event.model_dump(mode="json")), "processed": processed, "deprecated": deprecated,
    }


def _entity_row(entity: Entity) -> dict[str, Any]:
    return {"id": entity.id, "space": entity.space, "type": entity.type, "names": [normalize(n) for n in entity.names()],
            "json": _json(entity.model_dump(mode="json"))}


def _episode_row(episode: Episode) -> dict[str, Any]:
    return {"id": episode.id, "space": episode.space, "status": episode.status, "title": episode.title,
            "started_at": episode.started_at.isoformat(), "updated_at": episode.updated_at.isoformat(),
            "json": _json(episode.model_dump(mode="json")), "memories": episode.memory_ids, "entities": episode.entities,
            "follows": episode.follows,
            "steps": [{"key": f"{s.event_id}@{s.revision}", "order": s.order, "kind": s.kind} for s in episode.steps]}


def _relation_row(relation: EntityRelation) -> dict[str, Any]:
    return {"id": relation.id, "subject": relation.subject, "object": relation.object, "predicate": relation.predicate,
            "status": relation.status, "valid_from": relation.valid_from, "valid_to": relation.valid_to,
            "space": relation.space, "json": _json(relation.model_dump(mode="json"))}


def _batches(items: list, size: int = 500) -> Iterable[list]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


class GraphIndex:
    """Same interface as LocalIndex, plus vectors and graph traversal."""

    graph = True

    def __init__(self, driver, database: str = "neo4j"):
        self.driver = driver
        self.database = database
        self.driver.verify_connectivity()
        for statement in SCHEMA:
            self._run(statement)
        self._vector_key = ""

    def _run(self, query: str, **params: Any) -> list[dict[str, Any]]:
        records, _, _ = self.driver.execute_query(query, params, database_=self.database)
        return [record.data() for record in records]

    def close(self) -> None:
        self.driver.close()

    # ------------------------------------------------------------------ metadata / watermark
    def get_metadata(self) -> dict[str, str]:
        rows = self._run("MATCH (x:MemhubMeta {key: 'index'}) RETURN properties(x) AS p")
        return {k: str(v) for k, v in (rows[0]["p"] if rows else {}).items() if k != "key"}

    def _set_metadata(self, **values: Any) -> None:
        self._run("MERGE (x:MemhubMeta {key: 'index'}) SET x += $values", values={k: str(v) for k, v in values.items()})

    @property
    def generation(self) -> str:
        meta = self.get_metadata()
        return meta.get("index_generation", "") if meta.get("schema_version") == SCHEMA_VERSION else ""

    @property
    def watermark(self) -> str:
        return self.get_metadata().get("repository_head", "")

    def set_watermark(self, head: str) -> None:
        self._set_metadata(repository_head=head)

    def rebuild(self, repository: GitMemoryRepository) -> str:
        deprecated = repository.deprecated_events()
        processed = processed_keys(repository)
        with self.driver.session(database=self.database) as session:
            session.run("MATCH (n) WHERE n:Memory OR n:Event OR n:Entity OR n:Episode OR n:Category "
                        "CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 2000 ROWS").consume()
        entities = repository.list_entities()
        # Names first: events and memories are tokenised with them already in the dictionary.
        add_words(name for entity in entities for name in entity.names())
        memories = repository.list_memories()
        add_words(name for memory in memories for name in category_names(memory))
        events = [_event_row(e, e.key in processed, e.event_id in deprecated) for e in repository.list_events()]
        for rows in _batches(events):
            self._run(UPSERT_EVENTS, rows=rows)
        for rows in _batches([_entity_row(e) for e in entities]):
            self._run(UPSERT_ENTITIES, rows=rows)
        for rows in _batches([_memory_row(m) for m in memories]):
            self._run(UPSERT_MEMORIES, rows=rows)
        # Episodes are written in start order so each one can link to the episode it follows.
        for rows in _batches([_episode_row(e) for e in sorted(repository.list_episodes(), key=lambda e: e.started_at)]):
            self._run(UPSERT_EPISODES, rows=rows)
        for rows in _batches([_relation_row(r) for r in repository.list_relations()]):
            self._run(UPSERT_RELATIONS, rows=rows)
        self._run(LINK_SESSIONS)
        generation = f"graph_{uuid.uuid4().hex[:16]}"
        self._set_metadata(index_generation=generation, created_at=iso_now(), repository_head=repository.head(),
                           schema_version=SCHEMA_VERSION)
        return generation

    # ------------------------------------------------------------------ memories
    def upsert_memory(self, memory: Memory) -> None:
        add_words(category_names(memory))
        self._run(UPSERT_MEMORIES, rows=[_memory_row(memory)])

    # ------------------------------------------------------------------ categories
    def categories_in(self, spaces: list[str], statuses: list[str]) -> dict[str, int]:
        if not spaces or not statuses:
            return {}
        rows = self._run("MATCH (m:Memory)-[:IN_CATEGORY]->(c:Category) WHERE m.space IN $spaces AND m.status IN $statuses "
                         "RETURN c.name AS name, count(m) AS n", spaces=spaces, statuses=statuses)
        return {r["name"]: r["n"] for r in rows}

    def taxonomy_names(self, spaces: list[str]) -> set[str]:
        if not spaces:
            return set()
        rows = self._run("MATCH (a:Category)-[r:IS_A]->(b:Category) WHERE r.space IN $spaces RETURN a.name AS a, b.name AS b",
                         spaces=spaces)
        return {name for r in rows for name in (r["a"], r["b"])}

    def memories_in_categories(self, names: list[str], spaces: list[str], statuses: list[str],
                               limit: int = 50) -> list[dict[str, Any]]:
        if not names or not spaces or not statuses:
            return []
        rows = self._run(MEMORIES_IN_CATEGORIES, names=list(dict.fromkeys(normalize(n) for n in names)),
                         spaces=spaces, statuses=statuses)
        return closest_categories(
            [{"memory": Memory.model_validate_json(r["json"]), "category": r["category"], "rank": r["rank"],
              "hops": r["hops"]} for r in rows], limit)

    def memory_candidates(self, query_terms: list[str], spaces: list[str], statuses: list[str], limit: int = 200) -> list[dict[str, Any]]:
        if not spaces or not statuses or not query_terms:
            return []
        rows = self._run(
            "CALL db.index.fulltext.queryNodes('memory_terms', $q, {limit: $cand}) YIELD node, score "
            "WHERE node.space IN $spaces AND node.status IN $statuses "
            "RETURN node.json AS json, node.terms AS terms ORDER BY score DESC LIMIT $limit",
            q=_lucene(query_terms), cand=limit * 5, spaces=spaces, statuses=statuses, limit=limit,
        )
        return [{"memory": Memory.model_validate_json(r["json"]), "terms": set(r["terms"].split())} for r in rows]

    def entity_counts(self, statuses: list[str]) -> tuple[int, dict[str, int]]:
        """(memories with one of the statuses, how many of them each entity is about)."""
        if not statuses:
            return 0, {}
        total = self._run("MATCH (m:Memory) WHERE m.status IN $statuses RETURN count(m) AS n", statuses=statuses)[0]["n"]
        rows = self._run("MATCH (m:Memory)-[:ABOUT]->(n:Entity) WHERE m.status IN $statuses "
                         "RETURN n.id AS id, count(m) AS n", statuses=statuses)
        return total, {r["id"]: r["n"] for r in rows}

    def term_fingerprint(self) -> tuple:
        """Changes whenever a memory or a turn is written, so cached word rarity knows to recount."""
        row = self._run("CALL { MATCH (m:Memory) RETURN count(m) AS memories, max(m.updated_at) AS latest } "
                        "CALL { MATCH (e:Event) RETURN count(e) AS events, sum(CASE WHEN e.deprecated THEN 1 ELSE 0 END) AS gone } "
                        "RETURN memories, latest, events, gone")[0]
        return (self.generation, row["memories"], str(row["latest"]), row["events"], row["gone"])

    def term_documents(self, statuses: list[str], known: dict[str, set[str]] | None = None
                       ) -> tuple[list[set[str]], dict[str, set[str]]]:
        """(memory term sets, user-turn term sets by event key): the corpus for word rarity.

        Only the latest revision of each turn counts; turns already in `known` are not fetched again."""
        if not statuses:
            return [], {}
        known = known or {}
        memories = self._run("MATCH (m:Memory) WHERE m.status IN $statuses RETURN m.terms AS terms", statuses=statuses)
        keys = [r["key"] for r in self._run(
            "MATCH (e:Event) WHERE NOT e.deprecated WITH e.event_id AS id, max(e.revision) AS rev "
            "MATCH (e:Event {event_id: id, revision: rev}) WHERE NOT e.deprecated RETURN e.key AS key")]
        missing = [k for k in keys if k not in known]
        rows = self._run("MATCH (e:Event) WHERE e.key IN $keys RETURN e.key AS key, e.json AS json", keys=missing) \
            if missing else []
        fresh = {r["key"]: set(terms(SourceEvent.model_validate_json(r["json"]).user_text)) for r in rows}
        turns = {k: known[k] if k in known else fresh.get(k, set()) for k in keys}
        return [set((r["terms"] or "").split()) for r in memories], {k: t for k, t in turns.items() if t}

    def count_recallable_memories(self, spaces: list[str] | None, statuses: list[str]) -> int:
        if spaces == [] or not statuses:
            return 0
        rows = self._run("MATCH (m:Memory) WHERE m.status IN $statuses AND ($spaces IS NULL OR m.space IN $spaces) "
                         "RETURN count(*) AS n", statuses=statuses, spaces=spaces)
        return int(rows[0]["n"]) if rows else 0

    def recallable_memories(self, spaces: list[str] | None, statuses: list[str]) -> list[Memory]:
        if spaces == [] or not statuses:
            return []
        rows = self._run("MATCH (m:Memory) WHERE m.status IN $statuses AND ($spaces IS NULL OR m.space IN $spaces) "
                         "RETURN m.json AS json", statuses=statuses, spaces=spaces)
        return [Memory.model_validate_json(r["json"]) for r in rows]

    def recallable_memories_with_scenes(self, spaces: list[str] | None, statuses: list[str]) -> list[Memory]:
        if spaces == [] or not statuses:
            return []
        rows = self._run(
            "MATCH (m:Memory) WHERE m.status IN $statuses AND ($spaces IS NULL OR m.space IN $spaces) "
            "AND NOT m.json CONTAINS '\"applies_when\":\"\"' RETURN m.json AS json",
            statuses=statuses, spaces=spaces,
        )
        return [m for r in rows if (m := Memory.model_validate_json(r["json"])).applies_when]

    def memories_updated_since(self, since: str, statuses: list[str]) -> list[Memory]:
        rows = self._run("MATCH (m:Memory) WHERE m.updated_at > $since AND m.status IN $statuses "
                         "RETURN m.json AS json ORDER BY m.updated_at", since=since, statuses=statuses)
        return [Memory.model_validate_json(r["json"]) for r in rows]

    def status_counts(self) -> dict[str, int]:
        counts = {r["status"]: r["n"] for r in self._run(
            "MATCH (m:Memory) WHERE m.status IS NOT NULL RETURN m.status AS status, count(*) AS n")}
        counts["_unprocessed_turns"] = self._run(
            "MATCH (e:Event) WHERE NOT e.processed AND NOT e.deprecated RETURN count(*) AS n")[0]["n"]
        return counts

    def dependents(self, memory_id: str) -> list[str]:
        rows = self._run("MATCH (s:Memory)-[:REL {type: 'derived_from'}]->(:Memory {id: $id}) RETURN DISTINCT s.id AS id",
                         id=memory_id)
        return [r["id"] for r in rows]

    def memories_citing_event(self, event_id: str) -> list[Memory]:
        rows = self._run("MATCH (m:Memory)-[:SUPPORTED_BY]->(:Event {event_id: $id}) RETURN DISTINCT m.json AS json",
                         id=event_id)
        return [Memory.model_validate_json(r["json"]) for r in rows]

    # ------------------------------------------------------------------ vectors
    def ensure_vector_index(self, model: str, dimensions: int) -> None:
        key = f"{model}|{dimensions}"
        if self._vector_key == key:
            return
        meta = self.get_metadata()
        if f"{meta.get('vector_model')}|{meta.get('vector_dims')}" != key:
            if meta.get("vector_dims") and meta["vector_dims"] != str(dimensions):
                self._run("DROP INDEX memory_vec IF EXISTS")
            # Vectors of another model live in another space; never mix them.
            self._run("MATCH (m:Memory) WHERE m.embedding IS NOT NULL REMOVE m.embedding")
            self._run(f"CREATE VECTOR INDEX memory_vec IF NOT EXISTS FOR (m:Memory) ON m.embedding OPTIONS "
                      f"{{indexConfig: {{`vector.dimensions`: {int(dimensions)}, `vector.similarity_function`: 'cosine'}}}}")
            self._set_metadata(vector_model=model, vector_dims=dimensions)
        self._vector_key = key

    def set_memory_vectors(self, vectors: dict[str, list[float]], model: str, dimensions: int) -> None:
        self.ensure_vector_index(model, dimensions)
        self._run("UNWIND $rows AS row MATCH (m:Memory {id: row.id}) SET m.embedding = row.vector",
                  rows=[{"id": k, "vector": [float(x) for x in v]} for k, v in vectors.items()])

    def memories_missing_vector(self, statuses: list[str], limit: int, policies: list[str] | None = None) -> list[Memory]:
        clause = ""
        params: dict[str, Any] = {"statuses": statuses, "limit": limit}
        if policies is not None:
            # Nodes indexed before the policy property existed are treated as "inherit"; the caller
            # still re-checks the memory body before calling a remote provider.
            clause = "AND coalesce(m.embedding_policy, 'inherit') IN $policies "
            params["policies"] = policies
        rows = self._run("MATCH (m:Memory) WHERE m.status IN $statuses AND m.embedding IS NULL " + clause
                         + "RETURN m.json AS json LIMIT $limit", **params)
        return [Memory.model_validate_json(r["json"]) for r in rows]

    def vector_count(self) -> int:
        return self._run("MATCH (m:Memory) WHERE m.embedding IS NOT NULL RETURN count(*) AS n")[0]["n"]

    def clear_vectors(self) -> None:
        self._run("MATCH (m:Memory) WHERE m.embedding IS NOT NULL REMOVE m.embedding")

    def vector_search(self, vector, spaces: list[str], statuses: list[str], limit: int = 20) -> list[tuple[Memory, float]]:
        """Nearest memories with their cosine similarity."""
        if not self._vector_key or not spaces or not statuses:
            return []
        rows = self._run(
            "CALL db.index.vector.queryNodes('memory_vec', $cand, $vec) YIELD node, score "
            "WHERE node.space IN $spaces AND node.status IN $statuses RETURN node.json AS json, score LIMIT $limit",
            cand=limit * 5, vec=[float(x) for x in vector], spaces=spaces, statuses=statuses, limit=limit,
        )
        # Neo4j reports cosine as (1 + cos) / 2.
        return [(Memory.model_validate_json(r["json"]), 2 * r["score"] - 1) for r in rows]

    # ------------------------------------------------------------------ entities
    def upsert_entity(self, entity: Entity) -> None:
        add_words(entity.names())
        self._run(UPSERT_ENTITIES, rows=[_entity_row(entity)])

    def entities_in(self, spaces: list[str]) -> list[Entity]:
        if not spaces:
            return []
        rows = self._run("MATCH (n:Entity) WHERE n.space IN $spaces RETURN n.json AS json", spaces=spaces)
        return [Entity.model_validate_json(r["json"]) for r in rows]

    def find_entities(self, names: list[str], spaces: list[str]) -> list[Entity]:
        if not names or not spaces:
            return []
        rows = self._run("MATCH (n:Entity) WHERE n.space IN $spaces AND any(x IN n.names WHERE x IN $names) "
                         "RETURN n.json AS json", spaces=spaces, names=[normalize(n) for n in names])
        return [Entity.model_validate_json(r["json"]) for r in rows]

    def memories_about(self, entity_ids: list[str], spaces: list[str], statuses: list[str], limit: int = 50) -> list[dict[str, Any]]:
        """One hop: memories about the entities. Two hops: memories about entities that co-occur with them."""
        if not entity_ids or not spaces or not statuses:
            return []
        direct = self._run(
            "MATCH (m:Memory)-[:ABOUT]->(n:Entity) WHERE n.id IN $ids AND m.space IN $spaces AND m.status IN $statuses "
            "WITH m, count(n) AS n ORDER BY n DESC, m.updated_at DESC LIMIT $limit RETURN m.json AS json, n",
            ids=entity_ids, spaces=spaces, statuses=statuses, limit=limit,
        )
        neighbors = self._run(
            "MATCH (n:Entity)<-[:ABOUT]-(via:Memory)-[:ABOUT]->(n2:Entity)<-[:ABOUT]-(m:Memory) "
            "WHERE n.id IN $ids AND NOT n2.id IN $ids AND via.space IN $spaces AND via.status IN $statuses "
            "AND m.space IN $spaces AND m.status IN $statuses "
            "RETURN DISTINCT m.json AS json LIMIT $limit",
            ids=entity_ids, spaces=spaces, statuses=statuses, limit=limit,
        )
        return ([{"memory": Memory.model_validate_json(r["json"]), "entities": r["n"]} for r in direct]
                + [{"memory": Memory.model_validate_json(r["json"]), "entities": 0} for r in neighbors])

    # ------------------------------------------------------------------ raw turns
    def upsert_event(self, event: SourceEvent, processed: bool = False) -> None:
        self._run(UPSERT_EVENTS, rows=[_event_row(event, processed, False)])
        self._run(LINK_PREVIOUS_TURN, key=event.key)

    # ------------------------------------------------------------------ episodes and entity relations
    def upsert_episode(self, episode: Episode) -> None:
        self._run(UPSERT_EPISODES, rows=[_episode_row(episode)])

    def upsert_relation(self, relation: EntityRelation) -> None:
        self._run(UPSERT_RELATIONS, rows=[_relation_row(relation)])

    def episodes_in(self, spaces: list[str] | None) -> list[Episode]:
        if spaces == []:
            return []
        rows = self._run("MATCH (p:Episode) WHERE $spaces IS NULL OR p.space IN $spaces RETURN p.json AS json", spaces=spaces)
        return [Episode.model_validate_json(r["json"]) for r in rows]

    def relations_in(self, spaces: list[str] | None) -> list[EntityRelation]:
        if spaces == []:
            return []
        rows = self._run("MATCH ()-[r:RELATES]->() WHERE $spaces IS NULL OR r.space IN $spaces RETURN r.json AS json", spaces=spaces)
        return [EntityRelation.model_validate_json(r["json"]) for r in rows]

    def memories_in_range(self, start: str, end: str, spaces: list[str], statuses: list[str]) -> list[Memory]:
        if not spaces or not statuses:
            return []
        rows = self._run("MATCH (m:Memory) WHERE m.created_at >= $start AND m.created_at < $end AND m.space IN $spaces "
                         "AND m.status IN $statuses RETURN m.json AS json ORDER BY m.created_at",
                         start=start, end=end, spaces=spaces, statuses=statuses)
        return [Memory.model_validate_json(r["json"]) for r in rows]

    def recent_events(self, limit: int = 50, agent_id: str = "") -> list[dict[str, Any]]:
        rows = self._run("MATCH (e:Event) WHERE $agent = '' OR e.agent_id = $agent RETURN e.json AS json, "
                         "e.processed AS processed, e.deprecated AS deprecated ORDER BY e.occurred_at DESC LIMIT $limit",
                         agent=agent_id, limit=limit)
        return [{"event": SourceEvent.model_validate_json(r["json"]), "processed": bool(r["processed"]),
                 "deprecated": bool(r["deprecated"])} for r in rows]

    def mark_event_processed(self, key: str) -> None:
        self._run("MATCH (e:Event {key: $key}) SET e.processed = true", key=key)

    def mark_event_deprecated(self, event_id: str) -> None:
        self._run("MATCH (e:Event {event_id: $id}) SET e.deprecated = true", id=event_id)

    def get_event(self, event_id: str, revision: int | None = None, spaces: list[str] | None = None) -> SourceEvent | None:
        if spaces == []:
            return None
        rows = self._run(
            "MATCH (e:Event {event_id: $id}) WHERE ($rev IS NULL OR e.revision = $rev) "
            "AND ($spaces IS NULL OR (NOT e.deprecated AND e.space IN $spaces)) "
            "RETURN e.json AS json ORDER BY e.revision DESC LIMIT 1",
            id=event_id, rev=revision, spaces=spaces,
        )
        return SourceEvent.model_validate_json(rows[0]["json"]) if rows else None

    def previous_event(self, event: SourceEvent) -> SourceEvent | None:
        rows = self._run(
            "MATCH (e:Event {agent_id: $agent, session_id: $session}) "
            "WHERE e.space = $space AND e.turn_index < $turn AND NOT e.deprecated "
            "RETURN e.json AS json ORDER BY e.turn_index DESC, e.revision DESC LIMIT 20",
            agent=event.agent_id, session=event.session_id, space=event.space, turn=event.turn_index,
        )
        return usable_previous(event, (SourceEvent.model_validate_json(r["json"]) for r in rows))

    def previous_events(self, event: SourceEvent, limit: int) -> list[SourceEvent]:
        rows = self._run(
            "MATCH (e:Event {agent_id: $agent, session_id: $session}) "
            "WHERE e.space = $space AND e.turn_index < $turn AND NOT e.deprecated "
            "RETURN e.json AS json ORDER BY e.turn_index DESC, e.revision DESC LIMIT $cand",
            agent=event.agent_id, session=event.session_id, space=event.space, turn=event.turn_index, cand=limit * 4,
        )
        return usable_context(event, (SourceEvent.model_validate_json(r["json"]) for r in rows), limit)

    def recent_session_events(self, agent_id: str, session_id: str, spaces: list[str], limit: int = 2) -> list[SourceEvent]:
        """The session's latest captured turns the caller may read, newest first."""
        if not session_id or not spaces:
            return []
        rows = self._run(
            "MATCH (e:Event {agent_id: $agent, session_id: $session}) WHERE e.space IN $spaces AND NOT e.deprecated "
            "RETURN e.json AS json ORDER BY e.turn_index DESC, e.revision DESC LIMIT $cand",
            agent=agent_id, session=session_id, spaces=spaces, cand=limit * 3,
        )
        return _latest_turns((SourceEvent.model_validate_json(r["json"]) for r in rows), limit)

    def event_candidates(self, query_terms: list[str], spaces: list[str], unprocessed_only: bool, limit: int = 50) -> list[dict[str, Any]]:
        if not spaces or not query_terms:
            return []
        rows = self._run(
            "CALL db.index.fulltext.queryNodes('event_terms', $q, {limit: $cand}) YIELD node, score "
            "WHERE node.space IN $spaces AND NOT node.deprecated AND (NOT $unprocessed OR NOT node.processed) "
            "RETURN node.json AS json, node.terms AS terms ORDER BY score DESC LIMIT $limit",
            q=_lucene(query_terms), cand=limit * 5, spaces=spaces, unprocessed=unprocessed_only, limit=limit,
        )
        return [{"event": SourceEvent.model_validate_json(r["json"]), "terms": set(r["terms"].split())} for r in rows]

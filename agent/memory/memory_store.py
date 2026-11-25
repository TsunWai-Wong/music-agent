"""UserMemoryStore: the only writer to the memory log.

Every statement is scoped to one user. Rows are never updated or deleted: an
update inserts a successor, and a delete inserts a tombstone.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from openinference.semconv.trace import DocumentAttributes, SpanAttributes

from src.core.database import Database

from ..models import JsonObject
from ..monitoring import get_tracer
from .embedder import DOCUMENT_PROMPT, QUERY_PROMPT, Embedder, format_pgvector
from .types import (
    CHAT_SOURCE,
    MemoryContent,
    MemoryType,
    Operation,
    compute_expiry,
)

if TYPE_CHECKING:
    from src.config import Settings

logger = logging.getLogger(__name__)
tracer = get_tracer(__name__)

_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

_COLUMNS = """
    id, user_id, op, memory_type, content, confidence,
    supersedes_id, source_run_id, source, embedding_model, created_at,
    expires_at
"""

_INSERT_SQL = f"""
INSERT INTO memory.user_memories (
    user_id, op, memory_type, content, confidence,
    supersedes_id, source_run_id, source, embedding, embedding_model,
    expires_at
) VALUES (
    %(user_id)s, %(op)s, %(memory_type)s, %(content)s, %(confidence)s,
    %(supersedes_id)s, %(source_run_id)s, %(source)s, %(embedding)s::vector,
    %(embedding_model)s, %(expires_at)s
)
RETURNING {_COLUMNS}
"""

_ACTIVE_SQL = f"""
SELECT {_COLUMNS}
FROM memory.active_memories
WHERE user_id = %(user_id)s
  AND (%(types)s::text[] IS NULL OR memory_type = ANY(%(types)s))
  AND (%(source)s::text IS NULL OR source = %(source)s)
  AND confidence >= %(min_confidence)s
ORDER BY memory_type, id
"""

_GET_SQL = f"""
SELECT {_COLUMNS}
FROM memory.active_memories
WHERE user_id = %(user_id)s AND id = %(id)s
"""

_VECTOR_SQL = f"""
SELECT {_COLUMNS}, 1 - (embedding <=> %(query_vector)s::vector) AS score
FROM memory.active_memories
WHERE user_id = %(user_id)s
  AND embedding IS NOT NULL
  AND embedding_model = %(embedding_model)s
ORDER BY embedding <=> %(query_vector)s::vector
LIMIT %(limit)s
"""


class UserMemoryStore:
    """Read and write one user's memories."""

    def __init__(
        self, settings: Settings, db: Database, embedder: Embedder | None = None
    ) -> None:
        """Set up the store.

        Args:
            settings: Application settings.
            db: The database.
            embedder: Enables vector search. Optional.
        """
        self.settings = settings
        self.db = db
        self.embedder = embedder

    def ensure_schema(self) -> None:
        """Create the schema, table and view if missing. Safe to repeat."""
        with self.db as conn:
            with conn.cursor() as cur:
                cur.execute(_SCHEMA_PATH.read_text())
        logger.info("Memory schema present.")

    def add_memory(
        self, user_id: str, draft: MemoryContent, source_run_id: str
    ) -> JsonObject:
        """Record a new memory learned in chat.

        Args:
            user_id: The owner.
            draft: The memory.
            source_run_id: The run that found it.

        Returns:
            The new row.
        """
        return self._insert_draft(
            user_id, Operation.ADD, draft, CHAT_SOURCE, source_run_id=source_run_id
        )

    def update_memory(
        self, user_id: str, memory_id: int, draft: MemoryContent, source_run_id: str
    ) -> JsonObject:
        """Supersede a memory with a revised version.

        Args:
            user_id: The owner.
            memory_id: The memory to supersede.
            draft: The revised memory.
            source_run_id: The run that decided this.

        Returns:
            The new row.

        Raises:
            KeyError: It is not an active memory of this user.
        """
        target = self._get_memory(user_id, memory_id)
        return self._insert_draft(
            user_id,
            Operation.UPDATE,
            draft,
            target["source"],
            supersedes_id=memory_id,
            source_run_id=source_run_id,
        )

    def delete_memory(
        self, user_id: str, memory_id: int, source_run_id: str
    ) -> JsonObject:
        """Retire a memory by inserting a tombstone.

        Args:
            user_id: The owner.
            memory_id: The memory to retire.
            source_run_id: The run that decided this.

        Returns:
            The tombstone row.

        Raises:
            KeyError: It is not an active memory of this user.
        """
        target = self._get_memory(user_id, memory_id)
        return self._insert_tombstone(user_id, target, source_run_id)

    def replace_facts(
        self, user_id: str, source: str, facts: list[MemoryContent]
    ) -> dict[str, int]:
        """Make one source's memories match a new list of facts.

        Facts are compared by exact text. New texts are added, and gone texts
        get a tombstone. Rows from other sources are never touched. A save
        that stops halfway is fixed by running it again.

        Args:
            user_id: The owner.
            source: Where the facts come from, like "spotify". Never chat.
            facts: The full new list for this source.

        Returns:
            How many facts were added, removed and kept.

        Raises:
            ValueError: The source is chat.
        """
        if source == CHAT_SOURCE:
            raise ValueError("Chat memories cannot be replaced.")
        stored = {
            row["content"]: row for row in self.list_active(user_id, source=source)
        }
        new = {fact.content: fact for fact in facts}
        added = [fact for text, fact in new.items() if text not in stored]
        removed = [row for text, row in stored.items() if text not in new]

        for fact in added:
            self._insert_draft(user_id, Operation.ADD, fact, source)
        for row in removed:
            self._insert_tombstone(user_id, row)
        return {
            "added": len(added),
            "removed": len(removed),
            "kept": len(new) - len(added),
        }

    def _insert_draft(
        self,
        user_id: str,
        op: Operation,
        draft: MemoryContent,
        source: str,
        supersedes_id: int | None = None,
        source_run_id: str = "",
    ) -> JsonObject:
        """Embed a draft and insert it, deriving its expiry."""
        vector = self._embed_text(draft.content, DOCUMENT_PROMPT)
        return self._insert_row(
            {
                "user_id": user_id,
                "op": op.value,
                "memory_type": draft.memory_type.value,
                "content": draft.content,
                "confidence": draft.confidence,
                "supersedes_id": supersedes_id,
                "source_run_id": source_run_id,
                "source": source,
                "embedding": vector,
                "embedding_model": (
                    self.settings.embedding_model_name if vector else ""
                ),
                # Never from the caller: a model's TTL means nothing.
                "expires_at": compute_expiry(
                    draft.memory_type,
                    draft.confidence,
                    self.settings.memory_ttl_days,
                    self.settings.memory_inferred_ttl_days,
                ),
            },
        )

    def _insert_tombstone(
        self, user_id: str, target: JsonObject, source_run_id: str = ""
    ) -> JsonObject:
        """Insert a tombstone that retires an active row."""
        # CHECK constraints need a type and confidence, so reuse the target's.
        return self._insert_row(
            {
                "user_id": user_id,
                "op": Operation.INVALIDATE.value,
                "memory_type": target["memory_type"],
                "content": None,
                "confidence": target["confidence"],
                "supersedes_id": target["id"],
                "source_run_id": source_run_id,
                "source": target["source"],
                "embedding": None,
                "embedding_model": "",
                "expires_at": None,
            },
        )

    def _get_memory(self, user_id: str, memory_id: int) -> JsonObject:
        """Return one active memory of this user.

        Raises:
            KeyError: It is not an active memory of this user.
        """
        row = self._fetch_one(_GET_SQL, {"user_id": user_id, "id": memory_id})
        if row is None:
            raise KeyError(f"no active memory {memory_id} for this user")
        return row

    def list_active(
        self,
        user_id: str,
        types: Iterable[str] | None = None,
        min_confidence: int = 1,
        source: str | None = None,
    ) -> list[JsonObject]:
        """Return memories in force, grouped by type, oldest first.

        Args:
            user_id: The owner.
            types: Memory types to include. None includes all.
            min_confidence: The lowest confidence to include.
            source: Only rows from this source. None includes all.

        Returns:
            The rows.
        """
        return self._fetch_all(
            _ACTIVE_SQL,
            {
                "user_id": user_id,
                "types": [MemoryType(t).value for t in types] if types else None,
                "source": source,
                "min_confidence": min_confidence,
            },
        )

    def search_memories(
        self,
        user_id: str,
        query: str,
        limit: int,
        threshold: float = 0.0,
    ) -> list[JsonObject]:
        """Return what is known about this user that is relevant to a query.

        Args:
            user_id: The owner.
            query: The search text.
            limit: Most vector matches to return.
            threshold: Drop matches scoring below this.

        Returns:
            The rows.
        """
        with tracer.start_as_current_span(
            "memory_search", openinference_span_kind="retriever"
        ) as span:
            span.set_input(query)
            span.set_attribute("retriever.num_results", limit)

            rows = self._search_vectors(user_id, query, limit) if query else []
            if threshold:
                rows = [r for r in rows if r.get("score", 0) >= threshold]

            # Phoenix lists these under the span's retrieved documents.
            for i, row in enumerate(rows):
                doc = f"{SpanAttributes.RETRIEVAL_DOCUMENTS}.{i}"
                span.set_attributes(
                    {
                        f"{doc}.{DocumentAttributes.DOCUMENT_ID}": str(row["id"]),
                        f"{doc}.{DocumentAttributes.DOCUMENT_CONTENT}": row["content"],
                        f"{doc}.{DocumentAttributes.DOCUMENT_SCORE}": row["score"],
                    }
                )

            # Separates "nothing stored" from "nothing can be read".
            span.set_attribute("retriever.embedded", self.embedder is not None)
            span.set_attribute("retriever.hits", len(rows))
            return rows

    def _search_vectors(self, user_id: str, query: str, limit: int) -> list[JsonObject]:
        """Return nearest neighbours, or nothing without an embedder."""
        vector = self._embed_text(query, QUERY_PROMPT)
        if vector is None:
            return []
        return self._fetch_all(
            _VECTOR_SQL,
            {
                "user_id": user_id,
                "query_vector": vector,
                # Never compare distances across two embedding models.
                "embedding_model": self.settings.embedding_model_name,
                "limit": limit,
            },
        )

    def _insert_row(self, params: JsonObject) -> JsonObject:
        """Insert one memory row and return it.

        Args:
            params: The row's values.

        Returns:
            The new row.

        Raises:
            RuntimeError: The insert returned no row.
        """
        row = self._fetch_one(_INSERT_SQL, params)
        if row is None:
            raise RuntimeError("The insert returned no row.")
        return row

    # Rows are fetched inside the block: the connection closes on exit.
    def _fetch_one(self, sql: str, params: JsonObject) -> JsonObject | None:
        """Run a statement and return one row."""
        with self.db as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchone()

    def _fetch_all(self, sql: str, params: JsonObject) -> list[JsonObject]:
        """Run a statement and return all rows."""
        with self.db as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchall()

    def _embed_text(self, text: str, prompt: str) -> str | None:
        """Embed one string, or return None. Never raises.

        A failed embedding must not cost the memory write.
        """
        if self.embedder is None:
            return None
        try:
            return format_pgvector(self.embedder.encode_text(text, prompt))
        except Exception:
            logger.exception("Embedding failed; storing without a vector.")
            return None

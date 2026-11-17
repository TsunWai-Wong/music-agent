-- The memory store: an append-only log. Rows are never updated or deleted.
-- Status is derived in the active_memories view, not stored.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE SCHEMA IF NOT EXISTS memory;

CREATE TABLE IF NOT EXISTS memory.user_memories (
    id              BIGSERIAL PRIMARY KEY,
    user_id         TEXT        NOT NULL,
    op              TEXT        NOT NULL,
    memory_type     TEXT        NOT NULL,
    content         TEXT,
    confidence      SMALLINT    NOT NULL,
    supersedes_id   BIGINT      REFERENCES memory.user_memories(id),
    source_run_id   TEXT        NOT NULL DEFAULT '',
    -- EmbeddingGemma-300M's width. NULL when no model is available.
    embedding       vector(768),
    -- Never compare distances across two models.
    embedding_model TEXT        NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ,

    CONSTRAINT op_is_known
        CHECK (op IN ('add', 'update', 'invalidate')),
    CONSTRAINT memory_type_is_known
        CHECK (memory_type IN ('directive', 'profile', 'current', 'event')),
    CONSTRAINT confidence_in_range
        CHECK (confidence BETWEEN 1 AND 3),
    -- A tombstone carries no content; everything else must.
    CONSTRAINT content_matches_op
        CHECK ((op = 'invalidate') = (content IS NULL)),
    -- An add creates; the others must say what they replace.
    CONSTRAINT supersedes_matches_op
        CHECK ((op = 'add') = (supersedes_id IS NULL)),
    -- History is a chain, so concurrent writers cannot fork it.
    CONSTRAINT one_successor_per_memory
        UNIQUE (supersedes_id)
);

CREATE INDEX IF NOT EXISTS user_memories_user_type
    ON memory.user_memories (user_id, memory_type);

-- Where a row came from. A re-sync replaces only its own source.
-- Must come before the view, so the view picks up the column.
ALTER TABLE memory.user_memories
    ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'chat';

-- Excludes tombstones, superseded rows and expired rows.
CREATE OR REPLACE VIEW memory.active_memories AS
SELECT m.*
FROM memory.user_memories m
WHERE m.op <> 'invalidate'
  AND NOT EXISTS (
      SELECT 1
      FROM memory.user_memories s
      WHERE s.supersedes_id = m.id
  )
  AND (m.expires_at IS NULL OR m.expires_at > now());

-- Add this only when one user has tens of thousands of rows.
--
--   CREATE INDEX user_memories_hnsw ON memory.user_memories
--       USING hnsw (embedding vector_cosine_ops);

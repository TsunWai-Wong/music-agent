-- The scheduler's runs, seen items, page texts and sent messages.
-- See docs/scheduler.md.

CREATE SCHEMA IF NOT EXISTS scheduler;

-- One row per fire. The key is the scheduled time, not the run time.
CREATE TABLE IF NOT EXISTS scheduler.runs (
    task_id       TEXT        NOT NULL,
    scheduled_for TIMESTAMPTZ NOT NULL,
    status        TEXT        NOT NULL,
    started_at    TIMESTAMPTZ NOT NULL,
    finished_at   TIMESTAMPTZ,
    PRIMARY KEY (task_id, scheduled_for)
);

-- The old report_outcome state. Nothing reads it now.
DROP TABLE IF EXISTS scheduler.task_state;

-- Every item monitor_tool has returned to a task, by normalized URL.
CREATE TABLE IF NOT EXISTS scheduler.seen_items (
    task_id    TEXT        NOT NULL,
    item_key   TEXT        NOT NULL,
    first_seen TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (task_id, item_key)
);

-- The newest text monitor_webpage read for a task, by normalized URL.
CREATE TABLE IF NOT EXISTS scheduler.page_snapshots (
    task_id  TEXT        NOT NULL,
    url      TEXT        NOT NULL,
    text     TEXT        NOT NULL,
    saved_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (task_id, url)
);

-- Every update sent to the user. Error messages are not kept.
CREATE TABLE IF NOT EXISTS scheduler.messages (
    id      BIGSERIAL   PRIMARY KEY,
    task_id TEXT        NOT NULL,
    subject TEXT        NOT NULL,
    body    TEXT        NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS messages_task_sent_at
    ON scheduler.messages (task_id, sent_at DESC);

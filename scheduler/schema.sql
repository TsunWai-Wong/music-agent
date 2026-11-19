-- The scheduler's runs and per-fingerprint state. See docs/scheduler.md.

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

-- What the last run said about each fingerprint.
CREATE TABLE IF NOT EXISTS scheduler.task_state (
    task_id        TEXT        NOT NULL,
    fingerprint    TEXT        NOT NULL,
    status         TEXT        NOT NULL,
    title          TEXT        NOT NULL DEFAULT '',
    last_seen      TIMESTAMPTZ NOT NULL,
    last_delivered TIMESTAMPTZ,
    PRIMARY KEY (task_id, fingerprint)
);

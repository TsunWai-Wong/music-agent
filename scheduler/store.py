"""SQLite store for which fires already ran and what earlier runs said."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from src.config import Settings

from .outcome import Outcome, StateRecord

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    task_id       TEXT NOT NULL,
    scheduled_for TEXT NOT NULL,
    status        TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    PRIMARY KEY (task_id, scheduled_for)
);

CREATE TABLE IF NOT EXISTS task_state (
    task_id        TEXT NOT NULL,
    fingerprint    TEXT NOT NULL,
    status         TEXT NOT NULL,
    title          TEXT NOT NULL DEFAULT '',
    last_seen      TEXT NOT NULL,
    last_delivered TEXT,
    PRIMARY KEY (task_id, fingerprint)
);
"""


def _format_utc(when: datetime) -> str:
    """Format a time as UTC ISO-8601, which sorts as text.

    Args:
        when: An aware time.

    Returns:
        The formatted time.
    """
    return when.astimezone(timezone.utc).isoformat()


def _to_record(row: tuple[str, str, str, str | None]) -> StateRecord:
    """Build a state record from a task_state row.

    Args:
        row: status, title, last_seen and last_delivered.

    Returns:
        The record.
    """
    status, title, last_seen, last_delivered = row
    return StateRecord(
        status=status,
        title=title,
        last_seen=datetime.fromisoformat(last_seen),
        last_delivered=(
            datetime.fromisoformat(last_delivered) if last_delivered else None
        ),
    )


class SqliteStore:
    """Run bookkeeping and per-fingerprint state, in one file."""

    def __init__(self, settings: Settings) -> None:
        """Open the database and create its tables.

        Args:
            settings: Application settings.
        """
        self._path = settings.scheduler_db_path
        self._timeout = settings.scheduler_db_timeout_seconds
        self._lease_seconds = settings.scheduler_lease_seconds
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._open_connection() as conn:
            # WAL lets the clock read while a worker writes.
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)

    @contextmanager
    def _open_connection(self) -> Iterator[sqlite3.Connection]:
        """Open one connection for one transaction.

        A connection per call avoids sharing one across threads.

        Yields:
            The connection, committed on success.
        """
        conn = sqlite3.connect(self._path, timeout=self._timeout)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def claim_run(self, task_id: str, scheduled_for: datetime) -> bool:
        """Take one fire of a task. See docs/scheduler.md.

        Args:
            task_id: The task.
            scheduled_for: When the fire was scheduled. This is the key.

        Returns:
            True if this worker owns the fire, False if another one has it.
        """
        now = datetime.now(timezone.utc)
        expired_before = _format_utc(now - timedelta(seconds=self._lease_seconds))
        with self._open_connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO runs (task_id, scheduled_for, status, started_at)
                VALUES (?, ?, 'running', ?)
                ON CONFLICT (task_id, scheduled_for) DO UPDATE SET
                    started_at = excluded.started_at,
                    status = 'running'
                WHERE runs.status = 'running' AND runs.started_at < ?
                """,
                (task_id, _format_utc(scheduled_for), _format_utc(now), expired_before),
            )
            return cursor.rowcount == 1

    def finish_run(self, task_id: str, scheduled_for: datetime, status: str) -> None:
        """Close out a claimed run.

        Args:
            task_id: The task.
            scheduled_for: When the fire was scheduled.
            status: The run's outcome status.
        """
        with self._open_connection() as conn:
            conn.execute(
                """
                UPDATE runs SET status = ?, finished_at = ?
                WHERE task_id = ? AND scheduled_for = ?
                """,
                (
                    status,
                    _format_utc(datetime.now(timezone.utc)),
                    task_id,
                    _format_utc(scheduled_for),
                ),
            )

    def get_state(self, task_id: str, fingerprint: str) -> StateRecord | None:
        """Get what the last run said about one fingerprint.

        Args:
            task_id: The task.
            fingerprint: What the outcome was about.

        Returns:
            The state, or None if no run reported it.
        """
        with self._open_connection() as conn:
            row = conn.execute(
                """
                SELECT status, title, last_seen, last_delivered FROM task_state
                WHERE task_id = ? AND fingerprint = ?
                """,
                (task_id, fingerprint),
            ).fetchone()
        return _to_record(row) if row else None

    def get_last_problem(self, task_id: str) -> StateRecord | None:
        """Get the task's most recent state that is not ok.

        Args:
            task_id: The task.

        Returns:
            The state, or None if the task has no open problem.
        """
        with self._open_connection() as conn:
            row = conn.execute(
                """
                SELECT status, title, last_seen, last_delivered FROM task_state
                WHERE task_id = ? AND status != 'ok'
                ORDER BY last_seen DESC LIMIT 1
                """,
                (task_id,),
            ).fetchone()
        return _to_record(row) if row else None

    def clear_problems(self, task_id: str) -> None:
        """Mark every problem of a task as ok, so a return counts as new.

        Args:
            task_id: The task.
        """
        with self._open_connection() as conn:
            conn.execute(
                "UPDATE task_state SET status = 'ok' "
                "WHERE task_id = ? AND status != 'ok'",
                (task_id,),
            )

    def put_state(
        self,
        task_id: str,
        fingerprint: str,
        outcome: Outcome,
        now: datetime,
        delivered: bool,
    ) -> None:
        """Save this run as the new state for its fingerprint.

        last_delivered only moves when a message was sent.

        Args:
            task_id: The task.
            fingerprint: What the outcome was about.
            outcome: This run's verdict.
            now: The current time.
            delivered: Whether a message was sent.
        """
        with self._open_connection() as conn:
            conn.execute(
                """
                INSERT INTO task_state
                    (task_id, fingerprint, status, title, last_seen, last_delivered)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (task_id, fingerprint) DO UPDATE SET
                    status = excluded.status,
                    title = excluded.title,
                    last_seen = excluded.last_seen,
                    last_delivered = COALESCE(
                        excluded.last_delivered, task_state.last_delivered
                    )
                """,
                (
                    task_id,
                    fingerprint,
                    outcome.status,
                    outcome.title,
                    _format_utc(now),
                    _format_utc(now) if delivered else None,
                ),
            )

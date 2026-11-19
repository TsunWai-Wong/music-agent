"""Postgres store for which fires already ran and what earlier runs said."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent.memory.database import Database
from src.config import Settings

from .outcome import Outcome, StateRecord

_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


class PostgresStore:
    """Run bookkeeping and per-fingerprint state, in the app's Postgres."""

    def __init__(self, settings: Settings) -> None:
        """Connect to Postgres and create the tables if missing.

        Args:
            settings: Application settings.

        Raises:
            ValueError: DATABASE_URL is not set.
        """
        if settings.database_url is None:
            raise ValueError("The scheduler needs DATABASE_URL in .env.")
        self._db = Database(settings.database_url.get_secret_value())
        self._lease_seconds = settings.scheduler_lease_seconds
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        """Create the schema and tables if missing. Safe to repeat."""
        with self._db as conn:
            conn.execute(_SCHEMA_PATH.read_text())

    def claim_run(self, task_id: str, scheduled_for: datetime) -> bool:
        """Take one fire of a task. See docs/scheduler.md.

        Args:
            task_id: The task.
            scheduled_for: When the fire was scheduled. This is the key.

        Returns:
            True if this worker owns the fire, False if another one has it.
        """
        now = datetime.now(timezone.utc)
        expired_before = now - timedelta(seconds=self._lease_seconds)
        with self._db as conn:
            cursor = conn.execute(
                """
                INSERT INTO scheduler.runs AS r
                    (task_id, scheduled_for, status, started_at)
                VALUES (%s, %s, 'running', %s)
                ON CONFLICT (task_id, scheduled_for) DO UPDATE SET
                    started_at = excluded.started_at,
                    status = 'running'
                WHERE r.status = 'running' AND r.started_at < %s
                """,
                (task_id, scheduled_for, now, expired_before),
            )
            return cursor.rowcount == 1

    def finish_run(self, task_id: str, scheduled_for: datetime, status: str) -> None:
        """Close out a claimed run.

        Args:
            task_id: The task.
            scheduled_for: When the fire was scheduled.
            status: The run's outcome status.
        """
        with self._db as conn:
            conn.execute(
                """
                UPDATE scheduler.runs SET status = %s, finished_at = %s
                WHERE task_id = %s AND scheduled_for = %s
                """,
                (status, datetime.now(timezone.utc), task_id, scheduled_for),
            )

    def get_state(self, task_id: str, fingerprint: str) -> StateRecord | None:
        """Get what the last run said about one fingerprint.

        Args:
            task_id: The task.
            fingerprint: What the outcome was about.

        Returns:
            The state, or None if no run reported it.
        """
        with self._db as conn:
            row = conn.execute(
                """
                SELECT status, title, last_seen, last_delivered
                FROM scheduler.task_state
                WHERE task_id = %s AND fingerprint = %s
                """,
                (task_id, fingerprint),
            ).fetchone()
        return StateRecord.model_validate(row) if row else None

    def get_last_problem(self, task_id: str) -> StateRecord | None:
        """Get the task's most recent state that is not ok.

        Args:
            task_id: The task.

        Returns:
            The state, or None if the task has no open problem.
        """
        with self._db as conn:
            row = conn.execute(
                """
                SELECT status, title, last_seen, last_delivered
                FROM scheduler.task_state
                WHERE task_id = %s AND status != 'ok'
                ORDER BY last_seen DESC LIMIT 1
                """,
                (task_id,),
            ).fetchone()
        return StateRecord.model_validate(row) if row else None

    def clear_problems(self, task_id: str) -> None:
        """Mark every problem of a task as ok, so a return counts as new.

        Args:
            task_id: The task.
        """
        with self._db as conn:
            conn.execute(
                "UPDATE scheduler.task_state SET status = 'ok' "
                "WHERE task_id = %s AND status != 'ok'",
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
        with self._db as conn:
            conn.execute(
                """
                INSERT INTO scheduler.task_state AS s
                    (task_id, fingerprint, status, title, last_seen, last_delivered)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (task_id, fingerprint) DO UPDATE SET
                    status = excluded.status,
                    title = excluded.title,
                    last_seen = excluded.last_seen,
                    last_delivered = COALESCE(
                        excluded.last_delivered, s.last_delivered
                    )
                """,
                (
                    task_id,
                    fingerprint,
                    outcome.status,
                    outcome.title,
                    now,
                    now if delivered else None,
                ),
            )

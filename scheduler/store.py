"""Postgres store for runs, seen items, page texts and sent messages."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.config import Settings
from src.core.database import Database

from .models import RunResult, SentMessage

_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


class PostgresStore:
    """The scheduler's state, in the app's Postgres."""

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
            status: The run's status.
        """
        with self._db as conn:
            conn.execute(
                """
                UPDATE scheduler.runs SET status = %s, finished_at = %s
                WHERE task_id = %s AND scheduled_for = %s
                """,
                (status, datetime.now(timezone.utc), task_id, scheduled_for),
            )

    def get_last_status(self, task_id: str, before: datetime) -> str | None:
        """Get the status of the task's last finished run before a fire.

        Args:
            task_id: The task.
            before: The fire's scheduled time.

        Returns:
            The status, or None if no earlier run finished.
        """
        with self._db as conn:
            row = conn.execute(
                """
                SELECT status FROM scheduler.runs
                WHERE task_id = %s AND scheduled_for < %s
                    AND finished_at IS NOT NULL
                ORDER BY scheduled_for DESC LIMIT 1
                """,
                (task_id, before),
            ).fetchone()
        return row["status"] if row else None

    def get_recent_messages(self, task_id: str, limit: int) -> list[SentMessage]:
        """Get the messages most recently sent for a task.

        Args:
            task_id: The task.
            limit: How many to get.

        Returns:
            The messages, newest first.
        """
        with self._db as conn:
            rows = conn.execute(
                """
                SELECT subject, body, sent_at FROM scheduler.messages
                WHERE task_id = %s
                ORDER BY sent_at DESC, id DESC LIMIT %s
                """,
                (task_id, limit),
            ).fetchall()
        return [SentMessage.model_validate(row) for row in rows]

    def get_seen_keys(self, task_id: str, keys: list[str]) -> set[str]:
        """Find which item keys the task has seen before.

        Args:
            task_id: The task.
            keys: Normalized item URLs.

        Returns:
            The keys among them that are already saved.
        """
        if not keys:
            return set()
        with self._db as conn:
            rows = conn.execute(
                """
                SELECT item_key FROM scheduler.seen_items
                WHERE task_id = %s AND item_key = ANY(%s)
                """,
                (task_id, keys),
            ).fetchall()
        return {row["item_key"] for row in rows}

    def get_snapshot(self, task_id: str, url: str) -> str | None:
        """Get the text a task saved for one page.

        Args:
            task_id: The task.
            url: The page's normalized URL.

        Returns:
            The text, or None if the task never read the page.
        """
        with self._db as conn:
            row = conn.execute(
                """
                SELECT text FROM scheduler.page_snapshots
                WHERE task_id = %s AND url = %s
                """,
                (task_id, url),
            ).fetchone()
        return row["text"] if row else None

    def save_result(self, task_id: str, result: RunResult, now: datetime) -> None:
        """Save what a run found, in one transaction.

        Call it only after the result's message, if any, was sent.

        Args:
            task_id: The task.
            result: The seen keys, page texts and message to save.
            now: The current time.
        """
        with self._db as conn, conn.cursor() as cursor:
            if result.seen_keys:
                cursor.executemany(
                    """
                    INSERT INTO scheduler.seen_items (task_id, item_key, first_seen)
                    VALUES (%s, %s, %s)
                    ON CONFLICT DO NOTHING
                    """,
                    [(task_id, key, now) for key in result.seen_keys],
                )
            if result.snapshots:
                cursor.executemany(
                    """
                    INSERT INTO scheduler.page_snapshots (task_id, url, text, saved_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (task_id, url) DO UPDATE SET
                        text = excluded.text,
                        saved_at = excluded.saved_at
                    """,
                    [
                        (task_id, url, text, now)
                        for url, text in result.snapshots.items()
                    ],
                )
            if result.message:
                cursor.execute(
                    """
                    INSERT INTO scheduler.messages (task_id, subject, body, sent_at)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (task_id, result.message.subject, result.message.body, now),
                )

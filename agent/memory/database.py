"""Open Postgres connections for memory and the scheduler."""

import threading
from types import TracebackType

import psycopg
from psycopg.rows import DictRow, dict_row


class Database:
    """Give each `with` block its own connection, committed and closed on exit."""

    def __init__(self, url: str) -> None:
        """Store the connection URL.

        Args:
            url: The Postgres connection URL.
        """
        self.url = url
        # Several threads use this: the memory writer and scheduler workers.
        self._local = threading.local()

    def __enter__(self) -> psycopg.Connection[DictRow]:
        """Open a connection that returns rows as dicts.

        Returns:
            The open connection.
        """
        self._local.conn = psycopg.connect(self.url, row_factory=dict_row)
        return self._local.conn

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Commit on success, roll back on error, then close.

        Args:
            exc_type: The type of the raised exception, if any.
            exc: The raised exception, if any.
            traceback: Its traceback, if any.
        """
        self._local.conn.__exit__(exc_type, exc, traceback)

"""A small on-disk cache of API responses."""

import contextlib
import datetime as dt
import hashlib
import json
import os
import threading
from pathlib import Path
from typing import NamedTuple

from src.core.schema import JsonObject


class Fetched(NamedTuple):
    """An API response and when it really came from the API."""

    data: JsonObject
    fetched_at: dt.datetime


class DiskCache:
    """Stores one JSON file per request. Safe to share between threads."""

    def __init__(self, root: Path) -> None:
        """Set where files go.

        Args:
            root: The cache folder. It is created on first write.
        """
        self._root = root

    def read_entry(self, source: str, key: str, ttl_s: int) -> Fetched | None:
        """Return a cached response if it is still fresh.

        Args:
            source: The API the response came from.
            key: The request's key.
            ttl_s: The maximum age, in seconds.

        Returns:
            The response, or None if it is missing, stale or unreadable.
        """
        try:
            entry = json.loads(self._find_path(source, key).read_text())
            fetched_at = dt.datetime.fromisoformat(entry["fetched_at"])
            data = entry["data"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        age = dt.datetime.now(dt.UTC) - fetched_at
        return Fetched(data, fetched_at) if age.total_seconds() < ttl_s else None

    def write_entry(self, source: str, key: str, response: Fetched) -> None:
        """Save a response. A failed write only costs a later cache miss.

        Args:
            source: The API the response came from.
            key: The request's key.
            response: The response to save.
        """
        path = self._find_path(source, key)
        # Write then rename, so a parallel reader never sees half a file.
        temp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
        entry = {
            "fetched_at": response.fetched_at.isoformat(),
            "data": response.data,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp.write_text(json.dumps(entry))
            os.replace(temp, path)
        except OSError:
            with contextlib.suppress(OSError):
                temp.unlink(missing_ok=True)

    def _find_path(self, source: str, key: str) -> Path:
        """Return the file for a request."""
        name = hashlib.sha256(key.encode()).hexdigest()
        return self._root / source / f"{name}.json"

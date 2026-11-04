"""Space out requests to one API."""

import threading
import time


class RateLimiter:
    """Keeps a minimum gap between calls, across threads."""

    def __init__(self, interval_s: float) -> None:
        """Set the gap.

        Args:
            interval_s: The minimum seconds between calls. 0 means no limit.
        """
        self._interval_s = interval_s
        self._next_at = 0.0
        self._lock = threading.Lock()

    def wait_turn(self) -> None:
        """Block until the next call is allowed."""
        with self._lock:
            delay = self._next_at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._next_at = time.monotonic() + self._interval_s

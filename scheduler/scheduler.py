"""The loop that finds due fires and hands them to workers."""

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone

from src.config import Settings

from .runner import RunStatus, run_task
from .store import PostgresStore
from .task import ScheduledTask

logger = logging.getLogger(__name__)


class Scheduler:
    """In-process clock and worker pool over a set of tasks."""

    def __init__(
        self,
        settings: Settings,
        store: PostgresStore,
        tasks: tuple[ScheduledTask, ...],
    ) -> None:
        """Set up the pool and schedule each task.

        Args:
            settings: Application settings.
            store: Where runs and state are kept.
            tasks: The tasks to schedule.
        """
        self._store = store
        self._tick_seconds = settings.scheduler_tick_seconds
        self._deadline_seconds = settings.scheduler_run_deadline_seconds
        self._recent_limit = settings.scheduler_recent_messages
        self._tasks: dict[str, ScheduledTask] = {}
        # Only a plan, so losing it on restart is safe.
        self._next: dict[str, datetime | None] = {}
        self._pool = ThreadPoolExecutor(
            max_workers=settings.scheduler_max_workers, thread_name_prefix="run"
        )
        self._stop = threading.Event()

        for task in tasks:
            self.add_task(task)

    def add_task(self, task: ScheduledTask, now: datetime | None = None) -> None:
        """Schedule a task's next fire.

        Args:
            task: The task.
            now: The current time. None uses the clock.
        """
        now = now or datetime.now(timezone.utc)
        self._tasks[task.id] = task
        self._next[task.id] = task.trigger.find_next_fire(now)
        logger.info("Task %s scheduled for %s", task.id, self._next[task.id])

    def dispatch_due(self, now: datetime | None = None) -> int:
        """Send every due fire to a worker.

        Args:
            now: The current time. None uses the clock.

        Returns:
            How many fires were sent.
        """
        now = now or datetime.now(timezone.utc)
        dispatched = 0

        for task_id, fire_at in list(self._next.items()):
            if fire_at is None or fire_at > now:
                continue
            task = self._tasks[task_id]
            # From now, not fire_at, so missed fires are skipped.
            self._next[task_id] = task.trigger.find_next_fire(now)
            self._submit_run(task, fire_at)
            dispatched += 1

        return dispatched

    def run_forever(self) -> None:
        """Dispatch until stopped or Ctrl-C, then let running tasks finish."""
        logger.info("Scheduler started with %d task(s)", len(self._tasks))
        try:
            while not self._stop.wait(self._tick_seconds):
                self.dispatch_due()
        except KeyboardInterrupt:
            logger.info("Interrupted; waiting for running tasks")
        finally:
            # Queued fires are not claimed yet, so dropping them is safe.
            self._pool.shutdown(wait=True, cancel_futures=True)

    def stop_scheduler(self) -> None:
        """Ask run_forever to stop after its current tick."""
        self._stop.set()

    def _submit_run(self, task: ScheduledTask, fire_at: datetime) -> None:
        """Hand one fire to the pool.

        Args:
            task: The task.
            fire_at: When the fire was scheduled.
        """
        future = self._pool.submit(
            run_task,
            task,
            self._store,
            fire_at,
            self._deadline_seconds,
            self._recent_limit,
        )
        future.add_done_callback(lambda done: self._log_failure(task.id, done))

    @staticmethod
    def _log_failure(task_id: str, done: Future[RunStatus | None]) -> None:
        """Log an error that escaped run_task, since a Future hides it.

        Args:
            task_id: The task.
            done: The finished future.
        """
        if error := done.exception():
            logger.error("Dispatching task %s failed: %r", task_id, error)

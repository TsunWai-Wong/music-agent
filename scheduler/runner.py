"""Run one fire of one task: claim, run the agent, send, then save."""

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Literal

from agent.session import Session

from .models import Message, RunFailed, RunResult, SentMessage
from .notify_gate import read_send_decision
from .store import PostgresStore
from .task import ScheduledTask

logger = logging.getLogger(__name__)

RunStatus = Literal["ok", "error", "unsent"]


def run_task(
    task: ScheduledTask,
    store: PostgresStore,
    scheduled_for: datetime,
    deadline_seconds: float,
    recent_limit: int,
) -> RunStatus | None:
    """Run one fire end to end.

    Args:
        task: The task to run.
        store: Where runs and state are kept.
        scheduled_for: When the fire was scheduled.
        deadline_seconds: How long the agent may run.
        recent_limit: How many earlier messages the run reads.

    Returns:
        "ok", "error", or "unsent" when sending failed. None if another
        worker already had the fire.
    """
    if not store.claim_run(task.id, scheduled_for):
        logger.info(
            "Task %s at %s is already claimed", task.id, scheduled_for.isoformat()
        )
        return None

    status = _run_and_send(task, store, scheduled_for, deadline_seconds, recent_limit)
    store.finish_run(task.id, scheduled_for, status)
    return status


def _run_and_send(
    task: ScheduledTask,
    store: PostgresStore,
    scheduled_for: datetime,
    deadline_seconds: float,
    recent_limit: int,
) -> RunStatus:
    """Run the agent, send its answer if the gate allows it, then save.

    State is saved only after at least one channel sends, so a run that
    no channel sent is found again.

    Args:
        task: The task to run.
        store: Where runs and state are kept.
        scheduled_for: When the fire was scheduled.
        deadline_seconds: How long the agent may run.
        recent_limit: How many earlier messages the run reads.

    Returns:
        The run's status.
    """
    recent = store.get_recent_messages(task.id, recent_limit)
    try:
        result = _run_with_deadline(
            lambda: _run_agent(task, store, recent), deadline_seconds
        )
    except Exception as error:
        logger.exception("Task %s failed", task.id)
        _report_error(task, store, scheduled_for, error)
        return "error"

    if result.message:
        if not _send_all(task, result.message.subject, result.message.body):
            return "unsent"
        logger.info("Task %s sent its answer", task.id)
    else:
        logger.info("Task %s: nothing new to send", task.id)

    store.save_result(task.id, result, datetime.now(timezone.utc))
    return "ok"


def _run_agent(
    task: ScheduledTask, store: PostgresStore, recent: list[SentMessage]
) -> RunResult:
    """Run the task's agent once, and collect what to send and save.

    Args:
        task: The task to run.
        store: Read by the run's monitor tools.
        recent: Messages already sent for the task, newest first.

    Returns:
        The answer as the message, if the gate sends it, and the monitor's
        state.

    Raises:
        RunFailed: The agent gave an empty answer, or no gate decided.
    """
    run = task.build_run(store, recent)
    session = Session.begin_session(user_id=task.user_id)
    answer = run.agent.run_loop(task.prompt, session=session).strip()
    if not answer:
        raise RunFailed("the agent gave an empty answer")
    send = read_send_decision(session.event_store)
    return RunResult(
        message=Message(subject=task.id, body=answer) if send else None,
        seen_keys=list(run.monitor.seen_keys),
        snapshots=dict(run.monitor.snapshots),
    )


def _report_error(
    task: ScheduledTask,
    store: PostgresStore,
    scheduled_for: datetime,
    error: Exception,
) -> None:
    """Send an error message, unless the last run failed too.

    Args:
        task: The task that failed.
        store: Holds the earlier runs.
        scheduled_for: When this fire was scheduled.
        error: Why the run failed.
    """
    if store.get_last_status(task.id, scheduled_for) == "error":
        return
    _send_all(task, f"{task.id} failed", f"{type(error).__name__}: {error}")


def _send_all(task: ScheduledTask, subject: str, body: str) -> bool:
    """Send one message on each of the task's channels.

    A failed channel is logged and skipped.

    Args:
        task: The task whose channels send.
        subject: The message subject.
        body: The message text.

    Returns:
        True if at least one channel sent it.
    """
    sent = False
    for channel in task.channels:
        try:
            channel.send_message(subject, body)
            sent = True
        except Exception:
            logger.exception(
                "Task %s: sending via %s failed", task.id, type(channel).__name__
            )
    return sent


def _run_with_deadline[T](work: Callable[[], T], seconds: float) -> T:
    """Run work on a daemon thread and stop waiting after a deadline.

    The deadline is soft: the thread keeps going, but the worker moves on.

    Args:
        work: The work to run.
        seconds: How long to wait.

    Returns:
        What the work returned.

    Raises:
        TimeoutError: The work did not finish in time.
        BaseException: Whatever the work raised.
    """
    results: list[T] = []
    error: BaseException | None = None

    def _run_work() -> None:
        """Run the work and keep its result or error for the caller."""
        nonlocal error
        try:
            results.append(work())
        except BaseException as caught:
            error = caught

    thread = threading.Thread(target=_run_work, daemon=True, name="scheduled-run")
    thread.start()
    thread.join(seconds)

    if thread.is_alive():
        raise TimeoutError(f"run exceeded its {seconds}s deadline")
    if error is not None:
        raise error
    return results[0]

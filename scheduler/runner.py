"""Run one fire of one task: claim, run, decide, deliver, record."""

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timezone

from agent.session import Session

from .outcome import Outcome, OutcomeSink, StateRecord
from .store import PostgresStore
from .task import ScheduledTask

logger = logging.getLogger(__name__)

# The state key for an outcome with no fingerprint.
_DEFAULT_FINGERPRINT = "-"


def run_task(
    task: ScheduledTask,
    store: PostgresStore,
    scheduled_for: datetime,
    deadline_seconds: int,
) -> Outcome | None:
    """Run one fire end to end.

    Args:
        task: The task to run.
        store: Where runs and state are kept.
        scheduled_for: When the fire was scheduled.
        deadline_seconds: How long the agent may run.

    Returns:
        The run's outcome, or None if another worker already had it.
    """
    if not store.claim_run(task.id, scheduled_for):
        logger.info(
            "Task %s at %s is already claimed", task.id, scheduled_for.isoformat()
        )
        return None

    outcome = _execute_task(task, deadline_seconds)
    now = datetime.now(timezone.utc)
    fingerprint = outcome.fingerprint or _DEFAULT_FINGERPRINT
    is_ok = outcome.status == "ok"

    # An ok run compares against the last problem, so a recovery is seen.
    prior: StateRecord | None
    if is_ok:
        prior = store.get_last_problem(task.id)
    else:
        prior = store.get_state(task.id, fingerprint)

    delivered = False
    if decision := task.policy.decide_delivery(outcome, prior, now):
        try:
            task.channel.send_message(decision.subject, decision.body)
            delivered = True
            logger.info("Task %s delivered (%s)", task.id, decision.kind)
        except Exception:
            # Not marked delivered, so the next run tries again.
            logger.exception(
                "Task %s: delivery via %s failed",
                task.id,
                type(task.channel).__name__,
            )
    else:
        logger.info("Task %s: %s, nothing to deliver", task.id, outcome.status)

    store.put_state(task.id, fingerprint, outcome, now, delivered=delivered)
    if is_ok:
        store.clear_problems(task.id)
    store.finish_run(task.id, scheduled_for, outcome.status)
    return outcome


def _execute_task(task: ScheduledTask, deadline_seconds: int) -> Outcome:
    """Run a fresh agent and session once, and return what it reported.

    Args:
        task: The task to run.
        deadline_seconds: How long the agent may run.

    Returns:
        The reported outcome, or an "error" outcome if the run failed.
    """
    sink = OutcomeSink()
    try:
        agent = task.build_agent(sink)
        session = Session.begin_session(user_id=task.user_id)
        _run_with_deadline(
            lambda: agent.run_loop(task.prompt, session=session), deadline_seconds
        )
    except Exception as error:
        logger.exception("Task %s failed", task.id)
        return Outcome(
            status="error",
            title=f"{task.id} failed",
            body=f"{type(error).__name__}: {error}",
            fingerprint=f"run-failure:{task.id}",
        )

    if sink.outcome is None:
        return Outcome(
            status="error",
            title=f"{task.id} reported nothing",
            body="The run finished without calling the report_outcome tool.",
            fingerprint=f"no-report:{task.id}",
        )

    return sink.outcome


def _run_with_deadline(work: Callable[[], object], seconds: int) -> None:
    """Run work on a daemon thread and stop waiting after a deadline.

    The deadline is soft: the thread keeps going, but the worker moves on.

    Args:
        work: The work to run.
        seconds: How long to wait.

    Raises:
        TimeoutError: The work did not finish in time.
        BaseException: Whatever the work raised.
    """
    error: BaseException | None = None

    def _run_work() -> None:
        """Run the work and keep its error for the caller."""
        nonlocal error
        try:
            work()
        except BaseException as caught:
            error = caught

    thread = threading.Thread(target=_run_work, daemon=True, name="scheduled-run")
    thread.start()
    thread.join(seconds)

    if thread.is_alive():
        raise TimeoutError(f"run exceeded its {seconds}s deadline")
    if error is not None:
        raise error

"""Tests for the scheduler: cron, delivery policy, run_task and the store.

Store tests need Postgres. Run them with `docker compose up -d postgres`,
then `uv run pytest -m live tests/test_scheduler.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import cast

import pytest
from pydantic import ValidationError

from agent.agent import Agent
from agent.memory.database import Database
from agent.session import Session
from scheduler import (
    CronTrigger,
    DeliverAlways,
    DeliverOnTransition,
    OnceTrigger,
    Outcome,
    OutcomeSink,
    Policy,
    PostgresStore,
    ScheduledTask,
    StateRecord,
    run_task,
)
from src.config import Settings

_START = datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc)
_DEADLINE_SECONDS = 5


class _FakeAgent:
    """Reports a fixed outcome, or raises, instead of calling a model."""

    def __init__(
        self,
        sink: OutcomeSink,
        outcome: Outcome | None,
        error: Exception | None = None,
    ) -> None:
        """Set what the run does.

        Args:
            sink: Where the outcome is reported.
            outcome: The outcome to report. None reports nothing.
            error: Raised instead of reporting, if given.
        """
        self._sink = sink
        self._outcome = outcome
        self._error = error

    def run_loop(self, question: str, *, session: Session) -> str:
        """Report the outcome, or raise.

        Args:
            question: The task prompt. Ignored.
            session: The run's session. Ignored.

        Returns:
            The final answer.
        """
        if self._error:
            raise self._error
        if self._outcome:
            self._sink.report_outcome(
                self._outcome.status,
                self._outcome.title,
                self._outcome.body,
                self._outcome.fingerprint,
            )
        return "done"


class _ListChannel:
    """Keeps every message instead of sending it."""

    def __init__(self) -> None:
        """Start with no messages."""
        self.messages: list[tuple[str, str]] = []

    def send_message(self, subject: str, body: str) -> None:
        """Keep one message.

        Args:
            subject: The message subject.
            body: The message text.
        """
        self.messages.append((subject, body))


class _FakeStore:
    """Keeps runs and state in memory, the way PostgresStore keeps them."""

    def __init__(self) -> None:
        """Start with no claims and no state."""
        self._claimed: set[tuple[str, datetime]] = set()
        self._states: dict[tuple[str, str], StateRecord] = {}

    def claim_run(self, task_id: str, scheduled_for: datetime) -> bool:
        """Take a fire the first time only. Leases are left out.

        Args:
            task_id: The task.
            scheduled_for: When the fire was scheduled.

        Returns:
            True the first time, False after that.
        """
        key = (task_id, scheduled_for)
        if key in self._claimed:
            return False
        self._claimed.add(key)
        return True

    def finish_run(self, task_id: str, scheduled_for: datetime, status: str) -> None:
        """Do nothing. A finished fire stays claimed.

        Args:
            task_id: The task.
            scheduled_for: When the fire was scheduled.
            status: The run's outcome status.
        """

    def get_state(self, task_id: str, fingerprint: str) -> StateRecord | None:
        """Get the saved state of one fingerprint.

        Args:
            task_id: The task.
            fingerprint: What the outcome was about.

        Returns:
            The state, or None if none was saved.
        """
        return self._states.get((task_id, fingerprint))

    def get_last_problem(self, task_id: str) -> StateRecord | None:
        """Get the task's newest state that is not ok.

        Args:
            task_id: The task.

        Returns:
            The state, or None if the task has no open problem.
        """
        problems = [
            record
            for (owner, _), record in self._states.items()
            if owner == task_id and record.status != "ok"
        ]
        return max(problems, key=lambda record: record.last_seen, default=None)

    def clear_problems(self, task_id: str) -> None:
        """Mark every problem of a task as ok.

        Args:
            task_id: The task.
        """
        for key, record in list(self._states.items()):
            if key[0] == task_id and record.status != "ok":
                self._states[key] = record.model_copy(update={"status": "ok"})

    def put_state(
        self,
        task_id: str,
        fingerprint: str,
        outcome: Outcome,
        now: datetime,
        delivered: bool,
    ) -> None:
        """Save a run as the new state. last_delivered only moves on delivery.

        Args:
            task_id: The task.
            fingerprint: What the outcome was about.
            outcome: The run's verdict.
            now: The current time.
            delivered: Whether a message was sent.
        """
        prior = self._states.get((task_id, fingerprint))
        last_delivered = prior.last_delivered if prior else None
        if delivered:
            last_delivered = now
        self._states[(task_id, fingerprint)] = StateRecord(
            status=outcome.status,
            title=outcome.title,
            last_seen=now,
            last_delivered=last_delivered,
        )


@pytest.fixture
def store() -> PostgresStore:
    """Return an in-memory store, so run_task tests need no Postgres.

    Returns:
        The fake store, typed as the real one.
    """
    return cast(PostgresStore, _FakeStore())


@pytest.fixture
def live_store() -> PostgresStore:
    """Return a store on the Postgres in DATABASE_URL.

    Returns:
        The store.
    """
    return PostgresStore(Settings())


@pytest.fixture
def live_db() -> Database:
    """Return the Postgres in DATABASE_URL, for test setup and cleanup.

    Returns:
        The database.
    """
    url = Settings().database_url
    assert url is not None
    return Database(url.get_secret_value())


@pytest.fixture
def task_id(live_store: PostgresStore, live_db: Database) -> Iterator[str]:
    """Return a new task id, and delete its rows after the test.

    Args:
        live_store: Creates the tables before the test.
        live_db: Where the rows are deleted.

    Yields:
        The task id.
    """
    new_id = f"test-{uuid.uuid4().hex}"
    yield new_id
    with live_db as conn:
        conn.execute("DELETE FROM scheduler.runs WHERE task_id = %s", (new_id,))
        conn.execute(
            "DELETE FROM scheduler.task_state WHERE task_id = %s", (new_id,)
        )


def _age_runs(db: Database, task_id: str, seconds: int) -> None:
    """Move a task's run starts back, so their leases look older.

    Args:
        db: The database.
        task_id: The task.
        seconds: How far back to move them.
    """
    with db as conn:
        conn.execute(
            "UPDATE scheduler.runs "
            "SET started_at = started_at - make_interval(secs => %s) "
            "WHERE task_id = %s",
            (seconds, task_id),
        )


def _make_task(
    channel: _ListChannel,
    policy: Policy,
    outcomes: list[Outcome | None],
    error: Exception | None = None,
) -> ScheduledTask:
    """Build a task whose agent reports the next outcome on each run.

    Args:
        channel: Where messages go.
        policy: The delivery policy.
        outcomes: One outcome per run, in order. None reports nothing.
        error: Raised by the agent instead of reporting, if given.

    Returns:
        The task.
    """
    pending = list(outcomes)

    def _build_agent(sink: OutcomeSink) -> Agent:
        """Build a fake agent for the next run.

        Args:
            sink: Where the outcome is reported.

        Returns:
            The fake agent.
        """
        outcome = pending.pop(0) if pending else None
        return cast(Agent, _FakeAgent(sink, outcome, error))

    return ScheduledTask(
        id="check",
        trigger=OnceTrigger(at=_START),
        prompt="Check it.",
        build_agent=_build_agent,
        channel=channel,
        policy=policy,
    )


def _run_times(
    task: ScheduledTask, store: PostgresStore, count: int
) -> list[Outcome | None]:
    """Run a task several times, one minute apart.

    Args:
        task: The task.
        store: The store.
        count: How many runs.

    Returns:
        Each run's outcome.
    """
    return [
        run_task(task, store, _START + timedelta(minutes=i), _DEADLINE_SECONDS)
        for i in range(count)
    ]


def test_cron_seven_is_sunday() -> None:
    """Weekday 7 fires on Sunday."""
    trigger = CronTrigger(expr="0 8 * * 7")

    fire = trigger.find_next_fire(_START)

    assert fire == datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc)
    assert fire.weekday() == 6


def test_cron_rejects_weekday_eight() -> None:
    """Weekday 8 is out of range, not Monday."""
    with pytest.raises(ValidationError):
        CronTrigger(expr="0 8 * * 8")


def test_cron_rejects_unknown_time_zone() -> None:
    """A bad time zone is a validation error."""
    with pytest.raises(ValidationError):
        CronTrigger(expr="0 8 * * *", tz="Mars/Base")


def test_monitor_sends_new_alert_then_stays_silent(store: PostgresStore) -> None:
    """A new alert is sent once, and the same alert again is silent."""
    channel = _ListChannel()
    alert = Outcome(status="alert", title="Disk full", fingerprint="disk:/var")
    policy = DeliverOnTransition(renotify_after=None, notify_recovery=True)

    _run_times(_make_task(channel, policy, [alert, alert]), store, 2)

    assert [subject for subject, _ in channel.messages] == ["Disk full"]


def test_monitor_sends_recovery_and_return(store: PostgresStore) -> None:
    """An ok run after an alert recovers, and the alert coming back is new."""
    channel = _ListChannel()
    alert = Outcome(status="alert", title="Disk full", fingerprint="disk:/var")
    ok = Outcome(status="ok", title="All fine")
    policy = DeliverOnTransition(renotify_after=None, notify_recovery=True)

    _run_times(_make_task(channel, policy, [alert, ok, ok, alert]), store, 4)

    assert [subject for subject, _ in channel.messages] == [
        "Disk full",
        "Recovered: Disk full",
        "Disk full",
    ]


def test_run_task_delivers_ok_report(store: PostgresStore) -> None:
    """An ok report is sent through the channel."""
    channel = _ListChannel()
    report = Outcome(status="ok", title="Weekly digest", body="Three new songs.")

    [outcome] = _run_times(
        _make_task(channel, DeliverAlways(), [report]), store, 1
    )

    assert outcome == report
    assert channel.messages == [("Weekly digest", "Three new songs.")]


def test_run_task_turns_agent_error_into_outcome(store: PostgresStore) -> None:
    """An agent that raises gives an error outcome."""
    task = _make_task(
        _ListChannel(), DeliverAlways(), [], error=RuntimeError("boom")
    )

    [outcome] = _run_times(task, store, 1)

    assert outcome is not None
    assert outcome.status == "error"
    assert "boom" in outcome.body


def test_run_task_without_report_is_error(store: PostgresStore) -> None:
    """A run that never reports gives an error outcome."""
    task = _make_task(_ListChannel(), DeliverAlways(), [None])

    [outcome] = _run_times(task, store, 1)

    assert outcome is not None
    assert outcome.status == "error"
    assert outcome.fingerprint == "no-report:check"


def test_run_task_skips_claimed_fire(store: PostgresStore) -> None:
    """The same fire runs only once."""
    channel = _ListChannel()
    report = Outcome(status="ok", title="Digest")
    task = _make_task(channel, DeliverAlways(), [report, report])

    first = run_task(task, store, _START, _DEADLINE_SECONDS)
    second = run_task(task, store, _START, _DEADLINE_SECONDS)

    assert first == report
    assert second is None
    assert len(channel.messages) == 1


def test_store_needs_database_url() -> None:
    """Without DATABASE_URL the store fails before it connects."""
    settings = Settings().model_copy(update={"database_url": None})

    with pytest.raises(ValueError, match="DATABASE_URL"):
        PostgresStore(settings)


@pytest.mark.live
def test_store_claims_fire_once(live_store: PostgresStore, task_id: str) -> None:
    """A second claim of the same fire fails."""
    assert live_store.claim_run(task_id, _START)
    assert not live_store.claim_run(task_id, _START)


@pytest.mark.live
def test_store_retakes_expired_claim(
    live_store: PostgresStore, live_db: Database, task_id: str
) -> None:
    """A running claim older than the lease can be taken over."""
    lease_seconds = Settings().scheduler_lease_seconds
    live_store.claim_run(task_id, _START)

    _age_runs(live_db, task_id, lease_seconds + 1)

    assert live_store.claim_run(task_id, _START)


@pytest.mark.live
def test_store_keeps_finished_run(
    live_store: PostgresStore, live_db: Database, task_id: str
) -> None:
    """A finished run is never claimed again, even after the lease."""
    lease_seconds = Settings().scheduler_lease_seconds
    live_store.claim_run(task_id, _START)
    live_store.finish_run(task_id, _START, "ok")

    _age_runs(live_db, task_id, lease_seconds + 1)

    assert not live_store.claim_run(task_id, _START)


@pytest.mark.live
def test_store_round_trips_state(live_store: PostgresStore, task_id: str) -> None:
    """Saved state comes back with aware times, and keeps its last delivery."""
    alert = Outcome(status="alert", title="Disk full", fingerprint="disk:/var")
    later = _START + timedelta(hours=1)

    live_store.put_state(task_id, "disk:/var", alert, _START, delivered=True)
    live_store.put_state(task_id, "disk:/var", alert, later, delivered=False)
    record = live_store.get_state(task_id, "disk:/var")

    assert record is not None
    assert record == StateRecord(
        status="alert", title="Disk full", last_seen=later, last_delivered=_START
    )
    assert record.last_seen.tzinfo is not None
    assert live_store.get_state(task_id, "other") is None


@pytest.mark.live
def test_store_finds_and_clears_problems(
    live_store: PostgresStore, task_id: str
) -> None:
    """The newest problem is found, and none is left after clearing."""
    disk = Outcome(status="alert", title="Disk full")
    failure = Outcome(status="error", title="Run failed")
    ok = Outcome(status="ok", title="All fine")
    live_store.put_state(task_id, "disk", disk, _START, delivered=True)
    live_store.put_state(
        task_id, "failure", failure, _START + timedelta(minutes=1), delivered=True
    )
    live_store.put_state(
        task_id, "-", ok, _START + timedelta(minutes=2), delivered=False
    )

    problem = live_store.get_last_problem(task_id)
    live_store.clear_problems(task_id)

    assert problem is not None
    assert problem.title == "Run failed"
    assert live_store.get_last_problem(task_id) is None
    disk_state = live_store.get_state(task_id, "disk")
    assert disk_state is not None
    assert disk_state.status == "ok"

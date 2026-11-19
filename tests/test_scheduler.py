"""Tests for the scheduler: cron, delivery policy and run_task."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from agent.agent import Agent
from agent.session import Session
from scheduler import (
    CronTrigger,
    DeliverAlways,
    DeliverOnTransition,
    OnceTrigger,
    Outcome,
    OutcomeSink,
    Policy,
    ScheduledTask,
    SqliteStore,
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


@pytest.fixture
def store(tmp_path: Path) -> SqliteStore:
    """Return a store in a temporary folder.

    Args:
        tmp_path: A temporary folder from pytest.

    Returns:
        The store.
    """
    settings = Settings().model_copy(
        update={"scheduler_db_path": tmp_path / "db" / "scheduler.db"}
    )
    return SqliteStore(settings)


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
    task: ScheduledTask, store: SqliteStore, count: int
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


def test_monitor_sends_new_alert_then_stays_silent(store: SqliteStore) -> None:
    """A new alert is sent once, and the same alert again is silent."""
    channel = _ListChannel()
    alert = Outcome(status="alert", title="Disk full", fingerprint="disk:/var")
    policy = DeliverOnTransition(renotify_after=None, notify_recovery=True)

    _run_times(_make_task(channel, policy, [alert, alert]), store, 2)

    assert [subject for subject, _ in channel.messages] == ["Disk full"]


def test_monitor_sends_recovery_and_return(store: SqliteStore) -> None:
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


def test_run_task_delivers_ok_report(store: SqliteStore) -> None:
    """An ok report is sent through the channel."""
    channel = _ListChannel()
    report = Outcome(status="ok", title="Weekly digest", body="Three new songs.")

    [outcome] = _run_times(
        _make_task(channel, DeliverAlways(), [report]), store, 1
    )

    assert outcome == report
    assert channel.messages == [("Weekly digest", "Three new songs.")]


def test_run_task_turns_agent_error_into_outcome(store: SqliteStore) -> None:
    """An agent that raises gives an error outcome."""
    task = _make_task(
        _ListChannel(), DeliverAlways(), [], error=RuntimeError("boom")
    )

    [outcome] = _run_times(task, store, 1)

    assert outcome is not None
    assert outcome.status == "error"
    assert "boom" in outcome.body


def test_run_task_without_report_is_error(store: SqliteStore) -> None:
    """A run that never reports gives an error outcome."""
    task = _make_task(_ListChannel(), DeliverAlways(), [None])

    [outcome] = _run_times(task, store, 1)

    assert outcome is not None
    assert outcome.status == "error"
    assert outcome.fingerprint == "no-report:check"


def test_run_task_skips_claimed_fire(store: SqliteStore) -> None:
    """The same fire runs only once."""
    channel = _ListChannel()
    report = Outcome(status="ok", title="Digest")
    task = _make_task(channel, DeliverAlways(), [report, report])

    first = run_task(task, store, _START, _DEADLINE_SECONDS)
    second = run_task(task, store, _START, _DEADLINE_SECONDS)

    assert first == report
    assert second is None
    assert len(channel.messages) == 1

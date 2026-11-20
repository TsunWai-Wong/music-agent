"""Tests for the scheduler: cron, run_task and the store.

Store tests need Postgres. Run them with `docker compose up -d postgres`,
then `uv run pytest -m live tests/test_scheduler.py`.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import cast

import pytest
from pydantic import ValidationError

from agent.agent import Agent
from agent.prompts import PromptRegistry
from agent.session import Session
from scheduler import (
    AgentRun,
    CronTrigger,
    Message,
    Monitor,
    NotifyGate,
    OnceTrigger,
    PostgresStore,
    RunResult,
    RunStatus,
    ScheduledTask,
    SentMessage,
    run_task,
)
from src.config import Settings
from src.core.database import Database
from tests.fakes import FakeStore, ListChannel

_START = datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc)
_DEADLINE_SECONDS = 5.0
_RECENT_LIMIT = 2
_TOUR_KEY = "https://news.example.com/tour"
_SHOP_URL = "https://shop.example.com/album"


class _FixedRater:
    """Gives every answer the same novelty score."""

    def __init__(self, score: float) -> None:
        """Set the score.

        Args:
            score: The novelty score of every answer.
        """
        self._score = score

    def rate_novelty(self, answer: str, recent: list[SentMessage]) -> float:
        """Return the fixed score.

        Args:
            answer: The run's answer. Ignored.
            recent: Earlier messages. Ignored.

        Returns:
            The fixed score.
        """
        return self._score


@dataclass
class _Step:
    """What one scripted run does."""

    answer: str = "Tour dates are out."
    send: bool = True
    error: Exception | None = None
    sleep_seconds: float = 0.0
    decide: bool = True
    seen_keys: list[str] = field(default_factory=list)
    snapshots: dict[str, str] = field(default_factory=dict)


@dataclass
class _FakeMonitor:
    """Holds the state a run's monitor tools would keep."""

    seen_keys: list[str]
    snapshots: dict[str, str]


class _ScriptedAgent:
    """Answers like an agent with a notify gate, from a script."""

    def __init__(self, step: _Step, prompts: PromptRegistry) -> None:
        """Set what the run does.

        Args:
            step: The scripted run.
            prompts: Where the gate reads its rule.
        """
        self._step = step
        self._prompts = prompts
        self.questions: list[str] = []
        self.users: list[str | None] = []

    def run_loop(self, question: str, *, session: Session) -> str:
        """Answer, and let a real gate decide if the answer is sent.

        Args:
            question: The task prompt.
            session: The run's session.

        Returns:
            The scripted answer.
        """
        self.questions.append(question)
        self.users.append(session.user_id)
        time.sleep(self._step.sleep_seconds)
        if self._step.error:
            raise self._step.error
        if self._step.decide:
            score = 1.0 if self._step.send else 0.0
            gate = NotifyGate(
                "when_new", [], _FixedRater(score), 0.5, self._prompts, 2000
            )
            gate.on_run_end(session.begin_run(question), self._step.answer)
        return self._step.answer


class _ScriptedRuns:
    """Builds one scripted run per fire, and keeps what each was given."""

    def __init__(self, steps: list[_Step]) -> None:
        """Set the runs, in order.

        Args:
            steps: One scripted run per fire.
        """
        self._steps = list(steps)
        self._prompts = PromptRegistry(Settings().prompts_dir)
        self.agents: list[_ScriptedAgent] = []
        self.recent: list[list[SentMessage]] = []

    def build_run(self, store: PostgresStore, recent: list[SentMessage]) -> AgentRun:
        """Build the next scripted run.

        Args:
            store: The store. Ignored.
            recent: Earlier messages. Kept for the test.

        Returns:
            The run.
        """
        self.recent.append(recent)
        step = self._steps.pop(0)
        agent = _ScriptedAgent(step, self._prompts)
        self.agents.append(agent)
        monitor = _FakeMonitor(list(step.seen_keys), dict(step.snapshots))
        return AgentRun(agent=cast(Agent, agent), monitor=cast(Monitor, monitor))


@pytest.fixture
def fake_store() -> FakeStore:
    """Return an in-memory store, so run_task tests need no Postgres.

    Returns:
        The fake store.
    """
    return FakeStore()


@pytest.fixture
def channel() -> ListChannel:
    """Return a channel that keeps its messages.

    Returns:
        The channel.
    """
    return ListChannel()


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
        for table in ("runs", "seen_items", "page_snapshots", "messages"):
            conn.execute(f"DELETE FROM scheduler.{table} WHERE task_id = %s", (new_id,))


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


def _make_task(channel: ListChannel, runs: _ScriptedRuns) -> ScheduledTask:
    """Build a task whose runs follow a script.

    Args:
        channel: Where messages go.
        runs: The scripted runs.

    Returns:
        The task.
    """
    return ScheduledTask(
        id="check",
        trigger=OnceTrigger(at=_START),
        prompt="Check the tour.",
        channels=(channel,),
        user_id="fan",
        build_run=runs.build_run,
    )


def _run_times(
    task: ScheduledTask,
    store: FakeStore,
    count: int,
    deadline_seconds: float = _DEADLINE_SECONDS,
) -> list[RunStatus | None]:
    """Run a task several times, one minute apart.

    Args:
        task: The task.
        store: The fake store.
        count: How many runs.
        deadline_seconds: How long each run may take.

    Returns:
        Each run's status.
    """
    return [
        run_task(
            task,
            cast(PostgresStore, store),
            _START + timedelta(minutes=i),
            deadline_seconds,
            _RECENT_LIMIT,
        )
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


def test_agent_gets_the_prompt_and_the_user(
    fake_store: FakeStore, channel: ListChannel
) -> None:
    """The agent runs the task prompt in a session for the task's user."""
    runs = _ScriptedRuns([_Step()])

    _run_times(_make_task(channel, runs), fake_store, 1)

    assert runs.agents[0].questions == ["Check the tour."]
    assert runs.agents[0].users == ["fan"]


def test_sent_answer_is_saved_with_monitor_state(
    fake_store: FakeStore, channel: ListChannel
) -> None:
    """A sent answer is saved, with what the monitor tools saw."""
    runs = _ScriptedRuns([_Step(seen_keys=[_TOUR_KEY])])

    statuses = _run_times(_make_task(channel, runs), fake_store, 1)

    assert statuses == ["ok"]
    assert channel.messages == [("check", "Tour dates are out.")]
    assert fake_store.seen["check"] == {_TOUR_KEY}
    assert [message.body for message in fake_store.messages["check"]] == [
        "Tour dates are out."
    ]


def test_silent_run_still_saves_monitor_state(
    fake_store: FakeStore, channel: ListChannel
) -> None:
    """When the gate says not to send, the monitor state is still saved."""
    step = _Step(answer="Nothing new.", send=False, snapshots={_SHOP_URL: "HK$128"})
    runs = _ScriptedRuns([step])

    statuses = _run_times(_make_task(channel, runs), fake_store, 1)

    assert statuses == ["ok"]
    assert channel.messages == []
    assert fake_store.snapshots["check"] == {_SHOP_URL: "HK$128"}
    assert "check" not in fake_store.messages


def test_failed_send_saves_nothing_and_next_run_retries(
    fake_store: FakeStore, channel: ListChannel
) -> None:
    """A failed send leaves no state, so the next run sends again."""
    runs = _ScriptedRuns([_Step(seen_keys=[_TOUR_KEY]), _Step(seen_keys=[_TOUR_KEY])])
    task = _make_task(channel, runs)

    channel.fail = True
    assert _run_times(task, fake_store, 1) == ["unsent"]
    assert fake_store.seen.get("check", set()) == set()

    channel.fail = False
    second = run_task(
        task,
        cast(PostgresStore, fake_store),
        _START + timedelta(minutes=1),
        _DEADLINE_SECONDS,
        _RECENT_LIMIT,
    )
    assert second == "ok"
    assert channel.messages == [("check", "Tour dates are out.")]
    assert fake_store.seen["check"] == {_TOUR_KEY}


def test_one_failed_channel_still_saves(
    fake_store: FakeStore, channel: ListChannel
) -> None:
    """A run that one channel sent is saved, even if another channel fails."""
    broken = ListChannel()
    broken.fail = True
    runs = _ScriptedRuns([_Step(seen_keys=[_TOUR_KEY])])
    task = replace(_make_task(channel, runs), channels=(broken, channel))

    statuses = _run_times(task, fake_store, 1)

    assert statuses == ["ok"]
    assert channel.messages == [("check", "Tour dates are out.")]
    assert fake_store.seen["check"] == {_TOUR_KEY}


def test_error_is_sent_once_until_a_run_works(
    fake_store: FakeStore, channel: ListChannel
) -> None:
    """Errors in a row send one message. An error after a good run sends again."""
    runs = _ScriptedRuns(
        [
            _Step(error=RuntimeError("boom")),
            _Step(error=RuntimeError("boom")),
            _Step(send=False),
            _Step(error=RuntimeError("bust")),
        ]
    )

    statuses = _run_times(_make_task(channel, runs), fake_store, 4)

    assert statuses == ["error", "error", "ok", "error"]
    assert channel.messages == [
        ("check failed", "RuntimeError: boom"),
        ("check failed", "RuntimeError: bust"),
    ]


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        (_Step(answer="  "), "empty answer"),
        (_Step(decide=False), "no notify decision"),
    ],
)
def test_run_without_answer_or_decision_is_an_error(
    fake_store: FakeStore, channel: ListChannel, step: _Step, reason: str
) -> None:
    """An empty answer, or a run no gate judged, is an error.

    Args:
        fake_store: The fake store.
        channel: The channel.
        step: The scripted run.
        reason: What the error message must say.
    """
    statuses = _run_times(_make_task(channel, _ScriptedRuns([step])), fake_store, 1)

    assert statuses == ["error"]
    [(_, body)] = channel.messages
    assert reason in body


def test_slow_run_is_an_error(fake_store: FakeStore, channel: ListChannel) -> None:
    """A run past its deadline ends as an error."""
    runs = _ScriptedRuns([_Step(sleep_seconds=0.5)])

    statuses = _run_times(
        _make_task(channel, runs), fake_store, 1, deadline_seconds=0.05
    )

    assert statuses == ["error"]
    [(subject, body)] = channel.messages
    assert subject == "check failed"
    assert body.startswith("TimeoutError")


def test_run_reads_newest_messages(fake_store: FakeStore, channel: ListChannel) -> None:
    """The run gets the newest earlier messages, up to the limit."""
    fake_store.messages["check"] = [
        SentMessage(
            subject=f"m{hour}", body="text", sent_at=_START + timedelta(hours=hour)
        )
        for hour in range(3)
    ]
    runs = _ScriptedRuns([_Step()])

    _run_times(_make_task(channel, runs), fake_store, 1)

    assert [message.subject for message in runs.recent[0]] == ["m2", "m1"]


def test_run_task_skips_claimed_fire(
    fake_store: FakeStore, channel: ListChannel
) -> None:
    """The same fire runs only once."""
    task = _make_task(channel, _ScriptedRuns([_Step(), _Step()]))
    store = cast(PostgresStore, fake_store)

    first = run_task(task, store, _START, _DEADLINE_SECONDS, _RECENT_LIMIT)
    second = run_task(task, store, _START, _DEADLINE_SECONDS, _RECENT_LIMIT)

    assert first == "ok"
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
def test_store_last_status_skips_running_and_later_runs(
    live_store: PostgresStore, task_id: str
) -> None:
    """Only finished runs before the fire count."""
    live_store.claim_run(task_id, _START)
    live_store.finish_run(task_id, _START, "error")
    live_store.claim_run(task_id, _START + timedelta(minutes=1))
    live_store.claim_run(task_id, _START + timedelta(minutes=2))
    live_store.finish_run(task_id, _START + timedelta(minutes=2), "ok")

    assert live_store.get_last_status(task_id, _START) is None
    assert live_store.get_last_status(task_id, _START + timedelta(minutes=2)) == "error"
    assert live_store.get_last_status(task_id, _START + timedelta(minutes=3)) == "ok"


@pytest.mark.live
def test_store_saves_result(live_store: PostgresStore, task_id: str) -> None:
    """Seen keys, page texts and messages come back. A key is kept once."""
    first = RunResult(
        message=Message(subject="New", body="Two new items."),
        seen_keys=["https://a.example.com/1", "https://a.example.com/2"],
        snapshots={_SHOP_URL: "HK$128"},
    )
    second = RunResult(
        seen_keys=["https://a.example.com/1"], snapshots={_SHOP_URL: "HK$98"}
    )

    live_store.save_result(task_id, first, _START)
    live_store.save_result(task_id, second, _START + timedelta(hours=1))

    keys = ["https://a.example.com/1", "https://a.example.com/3"]
    assert live_store.get_seen_keys(task_id, keys) == {"https://a.example.com/1"}
    assert live_store.get_seen_keys(task_id, []) == set()
    assert live_store.get_snapshot(task_id, _SHOP_URL) == "HK$98"
    assert live_store.get_snapshot(task_id, "https://shop.example.com/other") is None
    [message] = live_store.get_recent_messages(task_id, 5)
    assert (message.subject, message.body, message.sent_at) == (
        "New",
        "Two new items.",
        _START,
    )
    assert message.sent_at.tzinfo is not None


@pytest.mark.live
def test_store_returns_newest_messages_first(
    live_store: PostgresStore, task_id: str
) -> None:
    """Recent messages come newest first, up to the limit."""
    for hour in range(3):
        result = RunResult(message=Message(subject=f"m{hour}", body="text"))
        live_store.save_result(task_id, result, _START + timedelta(hours=hour))

    recent = live_store.get_recent_messages(task_id, 2)

    assert [message.subject for message in recent] == ["m2", "m1"]

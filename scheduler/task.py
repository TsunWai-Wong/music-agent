"""One scheduled task, and the parts of one of its runs."""

from collections.abc import Callable
from dataclasses import dataclass

from agent.agent import Agent

from .delivery import Channel
from .models import SentMessage
from .monitor import Monitor
from .store import PostgresStore
from .trigger import Trigger


@dataclass(frozen=True)
class AgentRun:
    """One run's agent, and the monitor whose state is saved after it."""

    agent: Agent
    monitor: Monitor


@dataclass(frozen=True)
class ScheduledTask:
    """A task definition. Immutable and safe to share.

    build_run runs once per fire, so each run gets its own agent, monitor and
    notify gate. See docs/scheduler.md.
    """

    id: str
    trigger: Trigger
    prompt: str
    channels: tuple[Channel, ...]
    user_id: str | None
    build_run: Callable[[PostgresStore, list[SentMessage]], AgentRun]

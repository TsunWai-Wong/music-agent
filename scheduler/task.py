"""One scheduled task: when it runs, what it does, and who hears about it."""

from collections.abc import Callable
from dataclasses import dataclass

from agent.agent import Agent

from .delivery import Channel
from .outcome import OutcomeSink
from .policy import Policy
from .trigger import Trigger


@dataclass(frozen=True)
class ScheduledTask:
    """A task definition. Immutable and safe to share.

    build_agent runs once per fire, so each run gets its own agent. Use
    SkillRegistry.fork_registry() in it. See docs/scheduler.md.
    """

    id: str
    trigger: Trigger
    prompt: str
    build_agent: Callable[[OutcomeSink], Agent]
    channel: Channel
    policy: Policy
    user_id: str | None = None

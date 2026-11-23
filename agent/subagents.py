"""Sub-agents: fresh context, their own tools, their own middleware.

The model chooses some through expose_as_tool(). The system chooses the rest
through middleware. Guardrails stay system-chosen, or the model could skip them.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from opentelemetry import context as otel_context
from pydantic import BaseModel, ConfigDict, Field

from .event_store import RunState
from .monitoring import get_tracer

if TYPE_CHECKING:
    from src.config import Settings

    from .agent import Agent
    from .tool_registry import ToolRegistry

logger = logging.getLogger(__name__)
tracer = get_tracer(__name__)


class DepthExceeded(RuntimeError):
    """A sub-agent tried to spawn past its depth limit."""


class Mode(str, Enum):
    """When the caller collects a sub-agent's result."""

    BLOCKING = "blocking"
    DEFERRED = "deferred"
    ASYNC = "async"


class SubTask(BaseModel):
    """The brief. A sub-agent knows only what is written here."""

    model_config = ConfigDict(frozen=True)

    task: str
    context: str = ""
    inputs: dict[str, str] = Field(default_factory=dict)
    success_criteria: str = ""
    returns: str = ""

    def render_brief(self) -> str:
        """Return the brief as prompt text."""
        blocks = [self.task]
        if self.context:
            blocks.append(f"[Context]\n{self.context}")
        for name, value in self.inputs.items():
            blocks.append(f"[Input: {name}]\n{value}")
        if self.success_criteria:
            blocks.append(f"[Done when]\n{self.success_criteria}")
        if self.returns:
            blocks.append(f"[Report back]\n{self.returns}")
        return "\n\n".join(blocks)


class SubResult(BaseModel):
    """What a sub-agent returns, with usage for the parent's budget."""

    model_config = ConfigDict(frozen=True)

    name: str
    ok: bool
    text: str = ""
    tokens: int = 0
    steps: int = 0
    run_id: str = ""
    error: str = ""


@dataclass(frozen=True)
class SubAgentSpec:
    """How to build one sub-agent, and its limits.

    `build` is a factory because each spawn needs its own forked skills.
    """

    name: str
    build: Callable[[], Agent]
    max_steps: int
    max_depth: int
    default_mode: Mode = Mode.BLOCKING
    # Read by the model only when exposed as a tool.
    tool_description: str = ""


@dataclass
class Handle:
    """A ticket for a spawned sub-agent."""

    name: str
    seq: int
    _future: Future

    def is_done(self) -> bool:
        """Say whether the sub-agent has finished."""
        return self._future.done()

    def get_result(self, timeout: float | None = None) -> SubResult:
        """Wait for the result, up to `timeout` seconds."""
        return self._future.result(timeout=timeout)


class SubAgentRegistry:
    """Sub-agents by name. Every path lands on start_agent()."""

    def __init__(
        self, settings: Settings, pool: ThreadPoolExecutor | None = None
    ) -> None:
        """Set up the registry.

        Args:
            settings: Application settings.
            pool: The worker pool. None builds one from settings.
        """
        self.settings = settings
        self._specs: dict[str, SubAgentSpec] = {}
        self._pool = pool or ThreadPoolExecutor(
            max_workers=settings.subagent_max_workers, thread_name_prefix="subagent"
        )
        self._background: list[Handle] = []

    def register_agent(
        self,
        name: str,
        build: Callable[[], Agent],
        default_mode: Mode = Mode.BLOCKING,
        max_steps: int | None = None,
        max_depth: int | None = None,
        tool_description: str = "",
    ) -> SubAgentRegistry:
        """Register a sub-agent.

        Args:
            name: Its name.
            build: A factory that builds a fresh agent.
            default_mode: When callers collect its result.
            max_steps: Its step limit. None uses the configured one.
            max_depth: Its depth limit. None uses the configured one.
            tool_description: What the model reads if it is exposed as a tool.

        Returns:
            This registry.
        """
        self._specs[name] = SubAgentSpec(
            name=name,
            build=build,
            default_mode=default_mode,
            max_steps=(
                self.settings.subagent_max_steps if max_steps is None else max_steps
            ),
            max_depth=(
                self.settings.subagent_max_depth if max_depth is None else max_depth
            ),
            tool_description=tool_description,
        )
        return self

    def unregister_agent(self, name: str) -> None:
        """Remove a sub-agent, if present."""
        self._specs.pop(name, None)

    def get_spec(self, name: str) -> SubAgentSpec:
        """Return a sub-agent's spec.

        Raises:
            KeyError: The name is not registered.
        """
        if name not in self._specs:
            raise KeyError(f"unknown sub-agent {name!r}; have {sorted(self._specs)}")
        return self._specs[name]

    def describe_agents(self) -> str:
        """Return the registered sub-agents as text."""
        return (
            "\n".join(
                f"{s.name} [{s.default_mode.value}] "
                f"steps={s.max_steps} depth<={s.max_depth}"
                for s in self._specs.values()
            )
            or "(no sub-agents registered)"
        )

    def start_agent(
        self,
        name: str,
        task: SubTask,
        state: RunState,
        mode: Mode | None = None,
    ) -> Handle:
        """Start a sub-agent and return a ticket.

        Args:
            name: The sub-agent to start.
            task: Its brief.
            state: The parent's run.
            mode: When the caller collects it. None uses the spec's default.

        Returns:
            A ticket for the result.

        Raises:
            DepthExceeded: The parent is already at the depth limit.
        """
        spec = self.get_spec(name)
        mode = mode or spec.default_mode

        if state.depth >= spec.max_depth:
            raise DepthExceeded(
                f"{name} refused at depth {state.depth} (max_depth={spec.max_depth})"
            )

        # Stamped first, so a crash still leaves a record.
        dispatched = state.append_event(
            "spawn", "subagent_dispatched", key=name, mode=mode.value
        )
        child = state.create_child(task.task)

        # OTel context is thread-local, so attach it in the worker.
        parent_context = otel_context.get_current()

        def run_job() -> SubResult:
            """Run the sub-agent and record how it ended."""
            token = otel_context.attach(parent_context)
            try:
                with tracer.start_as_current_span(
                    f"subagent.{name}", openinference_span_kind="agent"
                ) as span:
                    span.set_input(task.render_brief())
                    try:
                        agent = spec.build()
                        text = agent.run_loop(
                            task.render_brief(), state=child, max_steps=spec.max_steps
                        )
                        span.set_output(text or "")
                        state.append_event(
                            "spawn",
                            "subagent_returned",
                            key=name,
                            of=dispatched.seq,
                            child_run_id=child.run_id,
                            tokens=child.total_tokens,
                        )
                        return SubResult(
                            name=name,
                            ok=True,
                            text=text or "",
                            tokens=child.total_tokens,
                            steps=child.count_steps(),
                            run_id=child.run_id,
                        )
                    except Exception as error:
                        logger.exception("sub-agent %s failed", name)
                        state.append_event(
                            "spawn",
                            "subagent_failed",
                            key=name,
                            of=dispatched.seq,
                            child_run_id=child.run_id,
                            tokens=child.total_tokens,
                            error=str(error),
                        )
                        return SubResult(
                            name=name,
                            ok=False,
                            tokens=child.total_tokens,
                            run_id=child.run_id,
                            error=f"{type(error).__name__}: {error}",
                        )
            finally:
                otel_context.detach(token)

        if mode is Mode.BLOCKING:
            # Inline: the caller waits anyway, and span nesting stays natural.
            future: Future = Future()
            future.set_result(run_job())
            return Handle(name, dispatched.seq, future)

        handle = Handle(name, dispatched.seq, self._pool.submit(run_job))
        if mode is Mode.ASYNC:
            # Kept so a process exit does not lose the work. See join_background.
            self._background.append(handle)
        return handle

    def join_background(self) -> list[SubResult]:
        """Wait for fire-and-forget work before the process exits.

        Returns:
            The results that finished within the configured timeout.
        """
        results = []
        for handle in self._background:
            try:
                results.append(
                    handle.get_result(
                        timeout=self.settings.subagent_join_timeout_seconds
                    )
                )
            except Exception as error:
                logger.warning("background sub-agent %s: %s", handle.name, error)
        self._background.clear()
        return results

    def expose_as_tool(
        self, tools: ToolRegistry, name: str, parallel_safe: bool = False
    ) -> None:
        """Let the model delegate to a sub-agent by calling a tool.

        Never use this for a guardrail: the model could decline to call it.

        Args:
            tools: The registry to add the tool to.
            name: The sub-agent to expose.
            parallel_safe: Whether calls may overlap. Only true if its tools
                share no mutable state, such as a browser or a workspace.
        """
        spec = self.get_spec(name)

        def delegate_task(
            task: str, context: str = "", state: RunState | None = None
        ) -> str:
            """Run the sub-agent. register_tool() reads the __doc__ set below."""
            if state is None:
                raise ValueError("a delegated task needs its parent's run state")
            brief = SubTask(task=task, context=context)
            return (
                self.start_agent(name, brief, state, mode=Mode.BLOCKING)
                .get_result()
                .text
            )

        summary = spec.tool_description or (
            f"Delegate a self-contained sub-task to the {name} agent."
        )
        delegate_task.__doc__ = (
            f"{summary}\n"
            "\n"
            "Args:\n"
            "    task: What to do, written so it stands alone — the specialist\n"
            "        starts fresh and sees none of this conversation.\n"
            "    context: Facts it needs that it cannot look up for itself.\n"
        )
        tools.register_tool(
            f"delegate_agent_{name}",
            delegate_task,
            wants_state=True,
            parallel_safe=parallel_safe,
        )

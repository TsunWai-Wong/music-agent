"""The checkpoints the agent loop stops at, and what they may decide.

Middleware hold configuration only. What they remember is on the log.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .event_store import RunState
from .models import JsonObject
from .monitoring import get_tracer

if TYPE_CHECKING:
    from .providers import ToolCall

tracer = get_tracer(__name__)


@dataclass(frozen=True)
class Continue:
    """Nothing to say. Ask the next middleware."""


@dataclass(frozen=True)
class Deny:
    """Do not run this. The reason goes back to the model."""

    reason: str

    def __str__(self) -> str:
        """Return the reason."""
        return self.reason


@dataclass(frozen=True)
class Replace:
    """Run it with these arguments instead."""

    arguments: JsonObject

    def __str__(self) -> str:
        """Return the arguments as text."""
        return str(self.arguments)


@dataclass(frozen=True)
class Pause:
    """Freeze the run and ask a person. The answer binds to `key`."""

    question: str
    key: str = ""

    def __str__(self) -> str:
        """Return the question."""
        return self.question


@dataclass(frozen=True)
class Stop:
    """End the run now."""

    reason: str

    def __str__(self) -> str:
        """Return the reason."""
        return self.reason


@dataclass(frozen=True)
class Inject:
    """Add this to what the model reads next. It must stand on its own."""

    message: str

    def __str__(self) -> str:
        """Return the message."""
        return self.message


Decision = Continue | Deny | Replace | Pause | Stop | Inject

CONTINUE = Continue()


@dataclass(frozen=True)
class HumanDecision:
    """What a person answered when a Pause reached them."""

    approved: bool
    key: str = ""
    note: str = ""


DECISION_SEAMS = (
    "on_run_start",
    "before_model",
    "before_tool",
    "on_model_stop",
    "on_resume",
    "on_run_end",
)

# A pipeline, not a decision: every after_tool middleware must apply.
TRANSFORM_SEAMS = ("after_tool",)

SEAMS = DECISION_SEAMS + TRANSFORM_SEAMS


class Middleware:
    """Base class. Every hook is a no-op, so override only what you need."""

    def on_run_start(self, state: RunState, question: str) -> Decision:
        """Check a run's question."""
        return CONTINUE

    def before_model(self, state: RunState) -> Decision:
        """Check before each model call."""
        return CONTINUE

    def before_tool(self, state: RunState, call: ToolCall) -> Decision:
        """Check one tool call before it runs."""
        return CONTINUE

    def on_model_stop(self, state: RunState, answer: str) -> Decision:
        """Check an answer. May fire several times if a gate sends it back."""
        return CONTINUE

    def on_resume(self, state: RunState, human: HumanDecision) -> Decision:
        """See a person's answer to a pause."""
        return CONTINUE

    def on_run_end(self, state: RunState, answer: str) -> Decision:
        """See the final answer once. The decision is ignored."""
        return CONTINUE

    def after_tool(
        self, state: RunState, output: str, call: ToolCall, evidence_id: str
    ) -> str:
        """Transform one tool result. Returns the output, not a decision.

        Args:
            state: The current run.
            output: The tool output so far.
            call: The tool call.
            evidence_id: The result's ID in this session, such as E3.

        Returns:
            The output.
        """
        return output


@dataclass(frozen=True)
class Registration:
    """One middleware's name and cost in the stack."""

    name: str
    cost: int
    mw: Middleware


class MiddlewareRegistry:
    """The middleware stack, indexed by seam and ordered by cost."""

    def __init__(self) -> None:
        """Start with an empty stack."""
        self._by_seam: dict[str, list[Registration]] = {s: [] for s in SEAMS}
        self._names: set[str] = set()

    def register_middleware(
        self, mw: Middleware, cost: int = 0, name: str | None = None
    ) -> MiddlewareRegistry:
        """Register a middleware under every seam it implements.

        Args:
            mw: The middleware.
            cost: Order hint: 0 is free, 1 is seconds, 2 is an API call.
            name: Its name. Defaults to the class name.

        Returns:
            This registry.

        Raises:
            ValueError: The name is taken, or it implements no seam, which is
                nearly always a misspelled hook.
        """
        name = name or type(mw).__name__
        if name in self._names:
            raise ValueError(f"middleware {name!r} is already registered")

        implemented = {
            seam
            for seam in SEAMS
            if getattr(type(mw), seam, None) is not getattr(Middleware, seam)
        }
        if not implemented:
            typos = sorted(
                attr
                for attr in vars(type(mw))
                if attr.startswith(("on_", "before_", "after_")) and attr not in SEAMS
            )
            raise ValueError(
                f"{name} implements no seam"
                + (f" — did you mean one of {SEAMS}? found {typos}" if typos else "")
            )

        for seam in implemented:
            self._by_seam[seam].append(Registration(name, cost, mw))
            # Stable sort: equal costs keep registration order.
            self._by_seam[seam].sort(key=lambda r: r.cost)
        self._names.add(name)
        return self

    def consult_seam(self, seam: str, state: RunState, *args: object) -> Decision:
        """Ask each middleware in cost order. The first non-Continue wins.

        Args:
            seam: A decision seam.
            state: The current run.
            *args: Arguments for the hook.

        Returns:
            The decision, which is also recorded on the log and on a span.
            A seam with no middleware gets no span.

        Raises:
            KeyError: The seam is not a decision seam.
        """
        if seam not in DECISION_SEAMS:
            raise KeyError(f"{seam!r} is not a decision seam: {DECISION_SEAMS}")

        regs = self._by_seam[seam]
        if not regs:
            return CONTINUE

        with tracer.start_as_current_span(
            seam, openinference_span_kind="guardrail"
        ) as span:
            span.set_attribute("middleware", [reg.name for reg in regs])
            for reg in regs:
                decision = getattr(reg.mw, seam)(state, *args)
                if not isinstance(decision, Continue):
                    kind = type(decision).__name__.lower()
                    detail = str(decision)
                    state.append_event(
                        seam,
                        kind,
                        key=getattr(decision, "key", ""),
                        by=reg.name,
                        detail=detail,
                    )
                    span.set_attributes(
                        {
                            "decision": kind,
                            "decision.by": reg.name,
                            "decision.detail": detail,
                        }
                    )
                    return decision
            span.set_attribute("decision", "continue")
            return CONTINUE

    def transform_value(
        self, seam: str, state: RunState, value: str, *args: object
    ) -> str:
        """Pass a value through every middleware at a transform seam.

        Args:
            seam: A transform seam.
            state: The current run.
            value: The value to transform.
            *args: Arguments for the hook.

        Returns:
            The transformed value.

        Raises:
            KeyError: The seam is not a transform seam.
        """
        if seam not in TRANSFORM_SEAMS:
            raise KeyError(f"{seam!r} is not a transform seam: {TRANSFORM_SEAMS}")

        for reg in self._by_seam[seam]:
            value = getattr(reg.mw, seam)(state, value, *args)
        return value

    def fork_stack(self, exclude: frozenset[str] = frozenset()) -> MiddlewareRegistry:
        """Build a stack for a sub-agent.

        Exclude ReviewGate, or a reviewer spawns its own reviewer forever.

        Args:
            exclude: Names of middleware to leave out.

        Returns:
            The new stack.
        """
        child = MiddlewareRegistry()
        seen: set[str] = set()
        for seam in SEAMS:
            for reg in self._by_seam[seam]:
                if reg.name in exclude or reg.name in seen:
                    continue
                child.register_middleware(reg.mw, reg.cost, reg.name)
                seen.add(reg.name)
        return child

    def describe_stack(self) -> str:
        """Return the pipeline as text, per seam, in firing order."""
        blocks = []
        for seam in SEAMS:
            regs = self._by_seam[seam]
            if regs:
                rows = "\n".join(f"  [{r.cost}] {r.name}" for r in regs)
                blocks.append(f"{seam}:\n{rows}")
        return "\n".join(blocks) or "(no middleware registered)"

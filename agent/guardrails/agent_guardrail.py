"""Guardrails that bound the agent's run."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..event_store import RunState
from ..middleware import CONTINUE, Decision, Inject, Middleware, Stop

if TYPE_CHECKING:
    from src.config import Settings


class StepBudget(Middleware):
    """Bound a run's steps from both ends. The count lives on the log."""

    def __init__(self, settings: Settings) -> None:
        """Set the bounds.

        Args:
            settings: Application settings.
        """
        self.max_steps = settings.step_budget_max
        self.min_steps = settings.step_budget_min

    def before_model(self, state: RunState) -> Decision:
        """Stop the run at the maximum."""
        if state.count_steps() >= self.max_steps:
            return Stop(f"Step budget exhausted ({self.max_steps} steps).")
        return CONTINUE

    def on_model_stop(self, state: RunState, answer: str) -> Decision:
        """Send the model back if it answered before the minimum."""
        steps = state.count_steps()
        if steps < self.min_steps:
            return Inject(
                f"You have taken {steps} of a required minimum "
                f"{self.min_steps} steps. Verify your work before answering."
            )
        return CONTINUE

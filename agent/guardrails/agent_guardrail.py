"""Guardrails that bound the agent's run."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..event_store import RunState
from ..middleware import CONTINUE, Decision, Inject, Middleware, Stop

if TYPE_CHECKING:
    from src.config import Settings


class AttemptBudget(Middleware):
    """Bound a run's model calls from both ends. The count lives on the log."""

    def __init__(self, settings: Settings) -> None:
        """Set the bounds.

        Args:
            settings: Application settings.
        """
        self.max_attempts = settings.attempt_budget_max
        self.min_attempts = settings.attempt_budget_min

    def before_model(self, state: RunState) -> Decision:
        """Stop the run at the maximum."""
        if state.attempts >= self.max_attempts:
            return Stop(f"Attempt budget exhausted ({self.max_attempts} turns).")
        return CONTINUE

    def on_model_stop(self, state: RunState, answer: str) -> Decision:
        """Send the model back if it answered before the minimum."""
        if state.attempts < self.min_attempts:
            return Inject(
                f"You have taken {state.attempts} of a required minimum "
                f"{self.min_attempts} steps. Verify your work before answering."
            )
        return CONTINUE

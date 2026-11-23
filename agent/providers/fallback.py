"""The ordered list of models to try, and which of them are resting."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from src.config import Settings

    from .model_registry import ModelProviderRegistry


class ProviderUnavailable(Exception):
    """A provider could not be built, for example with no SDK or credentials."""


class AllModelsFailed(Exception):
    """Every model in the chain failed. Carries the whole trail."""

    def __init__(self, failures: list[tuple[ModelChoice, Exception]]) -> None:
        """Build the message from each failure.

        Args:
            failures: Each model tried and what it raised.
        """
        self.failures = failures
        trail = "; ".join(
            f"{choice}: {type(error).__name__}: {error}" for choice, error in failures
        )
        super().__init__(f"all {len(failures)} model calls failed — {trail}")


class ModelChoice(BaseModel):
    """One provider-and-model pair, with the settings for calling it."""

    model_config = ConfigDict(frozen=True)

    provider: str
    # None uses the provider's default model.
    model: str | None = None
    max_attempts: int = Field(ge=1)
    # A hung provider blocks the chain. None means no limit.
    timeout: float | None = Field(gt=0)
    token_budget: int = Field(gt=0)

    @property
    def key(self) -> tuple[str, str | None]:
        """What a cooldown is remembered against."""
        return self.provider, self.model

    def __str__(self) -> str:
        """Return the choice as provider/model."""
        return f"{self.provider}/{self.model or 'default'}"


def load_chain(
    settings: Settings,
    registry: ModelProviderRegistry,
    chain: Sequence[ModelChoice | dict] | None = None,
) -> list[ModelChoice]:
    """Build the list of models to try, in order.

    Uses the first source found: `chain`, LLM_CHAIN, or LLM_PROVIDER and LLM_MODEL.

    Args:
        settings: Application settings.
        registry: Checks that each provider exists.
        chain: Models to try. A dict may leave out any setting.

    Returns:
        The validated chain.

    Raises:
        ValueError: The chain is empty.
        KeyError: A provider is unknown.
    """
    if chain is None:
        chain = settings.llm_chain
    if chain is None:
        chain = [{"provider": settings.llm_provider, "model": settings.llm_model}]
    if not chain:
        raise ValueError("A model chain needs at least one entry.")

    defaults = {
        "max_attempts": settings.llm_max_attempts,
        "timeout": settings.llm_timeout_seconds,
        "token_budget": settings.llm_token_budget,
    }
    choices = [
        choice if isinstance(choice, ModelChoice) else ModelChoice(**defaults | choice)
        for choice in chain
    ]
    # Fail now, not on the call that needed the fallback.
    for choice in choices:
        registry.get_provider(choice.provider)
    return choices


class CooldownRecord:
    """Which models are resting, and until when.

    A race between threads costs one wasted call, so a plain dict is enough.
    """

    def __init__(self) -> None:
        """Start with no model resting."""
        self.until: dict[tuple[str, str | None], float] = {}

    def rest_model(self, choice: ModelChoice, seconds: float) -> None:
        """Leave a model alone for some seconds."""
        self.until[choice.key] = time.monotonic() + seconds

    def get_ready_models(self, chain: list[ModelChoice]) -> list[ModelChoice]:
        """Return the choices worth trying, best first.

        If every model is resting, the whole chain comes back.

        Args:
            chain: The full chain.

        Returns:
            The models to try.
        """
        now = time.monotonic()
        ready = [choice for choice in chain if self.until.get(choice.key, 0.0) <= now]
        return ready or chain

"""Decide when to summarize history, and make the summary call."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .context_assembler import split_at_turn
from .event_store import HISTORY_SUMMARIZED, Event, RunState
from .middleware import CONTINUE, Decision, Middleware
from .prompts import PromptRegistry

if TYPE_CHECKING:
    from src.config import Settings

    from .llm_service import LLMService

logger = logging.getLogger(__name__)


class ContextBudget(Middleware):
    """Summarize older turns when the conversation gets expensive."""

    def __init__(
        self,
        settings: Settings,
        llm: LLMService,
        prompts: PromptRegistry,
        token_budget: int | None = None,
        summary_model: str | None = None,
    ) -> None:
        """Set the budget.

        Args:
            settings: Application settings.
            llm: The model service.
            prompts: Where the summary prompt is read from.
            token_budget: A fixed budget. None follows the next model in the chain.
            summary_model: The model that writes summaries.
        """
        self.llm = llm
        self._summary_prompt = prompts.get_prompt("summary")
        self.token_budget = token_budget
        self.compress_threshold = settings.context_compress_threshold
        self.keep_last_turns = settings.context_keep_last_turns
        self.summary_model = summary_model

    def before_model(self, state: RunState) -> Decision:
        """Summarize older turns if the last call passed the threshold."""
        # Lags by one call: a request's size is unknown until it is made.
        call = state.get_last_event("model_call")
        used = int(call.data.get("input_tokens", 0)) if call else 0
        budget = self.token_budget or self.llm.token_budget
        if used < budget * self.compress_threshold:
            return CONTINUE

        history = state.list_session_history()
        older, _ = split_at_turn(history, self.keep_last_turns)

        unsummarized = [e for e in older if e.kind != HISTORY_SUMMARIZED]
        if not unsummarized:
            return CONTINUE

        summary = self._summarize_events(older)
        if summary is None:
            return CONTINUE

        state.append_event(
            "before_model",
            HISTORY_SUMMARIZED,
            text=summary,
            covering=len(older),
        )
        logger.info("Compacted at %d tokens: summarized %d events", used, len(older))
        return CONTINUE

    def _summarize_events(self, events: list[Event]) -> str | None:
        """Summarize the text of older turns, or return None on failure."""
        transcript = "\n\n".join(f"{e.kind}: {e.text}" for e in events if e.text)
        if not transcript:
            return None
        try:
            response = self.llm.send_chat(
                messages=[self.llm.build_user_message(transcript)],
                system=self._summary_prompt,
                model=self.summary_model,
            )
        except Exception:
            logger.exception("Summarizing the conversation failed; keeping history.")
            return None
        return response.text or None

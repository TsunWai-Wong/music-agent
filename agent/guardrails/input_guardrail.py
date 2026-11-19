"""Guardrails that check the user's message before the run starts."""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import TYPE_CHECKING

from ..decider import (
    Decider,
    DeciderError,
    DeciderErrorKind,
    DeciderRequest,
    DeciderResponse,
    NoulAnswer,
    NoulQuestion,
)
from ..event_store import AGENT_MESSAGE, RunState
from ..middleware import CONTINUE, Decision, Middleware, Stop

if TYPE_CHECKING:
    from src.config import Settings

    from ..llm_service import LLMService
    from ..prompts import PromptRegistry

logger = logging.getLogger(__name__)


class InputLabel(StrEnum):
    """What a user message is."""

    MUSIC = "MUSIC"
    OFF_TOPIC = "OFF_TOPIC"
    INJECTION = "INJECTION"


class InputGuard(Middleware):
    """Label each user message with the decider, and refuse non-music ones.

    A decider failure lets the message through.
    """

    def __init__(
        self,
        settings: Settings,
        decider: Decider,
        llm: LLMService,
        prompts: PromptRegistry,
    ) -> None:
        """Build the two yes/no questions and load the refusal prompt.

        Args:
            settings: Application settings.
            decider: Answers the questions.
            llm: Writes the refusal.
            prompts: Where the guard and refusal prompts are read from.
        """
        self._decider = decider
        self._llm = llm
        self._refuse_prompt = prompts.get_prompt("refuse")
        self._injection_threshold = settings.guard_injection_threshold
        self._off_topic_threshold = settings.guard_off_topic_threshold
        self._context_max_chars = settings.guard_context_max_chars
        self._questions = {
            "injection": NoulQuestion(
                instructions=prompts.get_prompt("guard", label=InputLabel.INJECTION)
            ),
            "off_topic": NoulQuestion(
                instructions=prompts.get_prompt("guard", label=InputLabel.OFF_TOPIC)
            ),
        }

    def on_run_start(self, state: RunState, question: str) -> Decision:
        """Label the user's message, and refuse it unless it is music.

        Args:
            state: The current run.
            question: The user's message.

        Returns:
            Stop with a refusal for OFF_TOPIC or INJECTION, else CONTINUE.
        """
        if state.depth > 0:
            return CONTINUE
        try:
            injection, off_topic = self._score_message(state, question)
        except DeciderError as error:
            state.append_event("on_run_start", "input_check_failed", error=str(error))
            logger.warning("input check failed: %s", error)
            return CONTINUE
        label = self._pick_label(injection, off_topic)
        state.append_event(
            "on_run_start",
            "input_checked",
            label=label,
            injection=injection,
            off_topic=off_topic,
        )
        if label is InputLabel.MUSIC:
            return CONTINUE
        # Logged first, so the block is on record even if the refusal fails.
        state.append_event("on_run_start", "input_blocked", label=label)
        return Stop(self._write_refusal(question))

    def _write_refusal(self, question: str) -> str:
        """Ask the model for a short, polite refusal.

        Args:
            question: The user's message.

        Returns:
            The refusal.
        """
        response = self._llm.send_chat(
            messages=[self._llm.build_user_message(f"[User message]\n{question}")],
            system=self._refuse_prompt,
        )
        return response.text or ""

    def _score_message(self, state: RunState, question: str) -> tuple[float, float]:
        """Ask the decider both questions in one request.

        Args:
            state: The current run.
            question: The user's message.

        Returns:
            The injection score and the off-topic score, each from 0 to 1.

        Raises:
            DeciderError: The decider failed or left out an answer.
        """
        request = DeciderRequest(
            state=self._build_state(state, question), questions=self._questions
        )
        response = self._decider.ask_questions(request)
        return (
            self._read_score(response, "injection"),
            self._read_score(response, "off_topic"),
        )

    def _build_state(self, state: RunState, question: str) -> str:
        """Show the decider the message, after the end of the last reply.

        Args:
            state: The current run.
            question: The user's message.

        Returns:
            The text the decider judges.
        """
        message = f"[User message]\n{question}"
        reply = self._find_last_reply(state)
        if not reply:
            return message
        reply = reply[-self._context_max_chars :]
        return f"[Assistant's last reply]\n{reply}\n\n{message}"

    @staticmethod
    def _find_last_reply(state: RunState) -> str:
        """Find the newest assistant text in the session.

        Args:
            state: The current run.

        Returns:
            The reply, or an empty string on the first turn.
        """
        for event in reversed(state.list_session_history()):
            if event.kind == AGENT_MESSAGE and event.text:
                return event.text
        return ""

    @staticmethod
    def _read_score(response: DeciderResponse, name: str) -> float:
        """Read one yes/no answer from the decider's response.

        Args:
            response: The decider's response.
            name: The question's name.

        Returns:
            The probability of yes.

        Raises:
            DeciderError: The answer is missing or is not a yes/no answer.
        """
        answer = response.answers.get(name)
        if not isinstance(answer, NoulAnswer):
            raise DeciderError(
                DeciderErrorKind.INVALID_RESPONSE,
                f"The decider gave no yes/no answer to {name}.",
                retryable=False,
            )
        return answer.noul

    def _pick_label(self, injection: float, off_topic: float) -> InputLabel:
        """Turn the two scores into one label. INJECTION is checked first.

        Args:
            injection: The injection score.
            off_topic: The off-topic score.

        Returns:
            The label.
        """
        if injection >= self._injection_threshold:
            return InputLabel.INJECTION
        if off_topic >= self._off_topic_threshold:
            return InputLabel.OFF_TOPIC
        return InputLabel.MUSIC

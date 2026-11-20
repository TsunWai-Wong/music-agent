"""Rate how new a run's answer is, compared with the messages sent before."""

from collections.abc import Callable
from typing import Protocol

from pydantic import BaseModel, Field

from agent.decider import Decider, DeciderRequest, NoulAnswer, NoulQuestion
from agent.llm_service import LLMService

from .models import RunFailed, SentMessage, format_messages


class NoveltyRater(Protocol):
    """Gives an answer a novelty score."""

    def rate_novelty(self, answer: str, recent: list[SentMessage]) -> float:
        """Rate how much the answer tells the user that is new.

        Args:
            answer: The run's final answer.
            recent: Messages already sent for the task, newest first.

        Returns:
            The novelty score, from 0 for nothing new to 1 for all new.
        """


class DeciderNovelty:
    """Rates novelty with the decider, as the probability of new news."""

    def __init__(
        self, decider: Decider, instructions: str, message_max_chars: int
    ) -> None:
        """Set up the rater.

        Args:
            decider: Answers the yes/no question.
            instructions: The question, from prompts/novelty.md.
            message_max_chars: The most of each message the decider reads.
        """
        self._decider = decider
        self._question = NoulQuestion(instructions=instructions)
        self._message_max_chars = message_max_chars

    def rate_novelty(self, answer: str, recent: list[SentMessage]) -> float:
        """Ask the decider if the answer tells the user something new.

        Args:
            answer: The run's final answer.
            recent: Messages already sent for the task, newest first.

        Returns:
            The probability that it does.

        Raises:
            RunFailed: The decider gave no yes/no answer.
            DeciderError: The decider failed.
        """
        request = DeciderRequest(
            state=_build_state(answer, recent, self._message_max_chars),
            questions={"novelty": self._question},
        )
        result = self._decider.ask_questions(request).answers.get("novelty")
        if not isinstance(result, NoulAnswer):
            raise RunFailed("the decider gave no novelty answer")
        return result.noul


class NoveltyScore(BaseModel):
    """The model's novelty rating."""

    novelty: float = Field(
        description="The probability that the answer is yes, from 0 to 1."
    )


class LLMNovelty:
    """Rates novelty with one structured model call, when there is no decider."""

    def __init__(
        self,
        build_llm: Callable[[], LLMService],
        instructions: str,
        timeout: float,
        message_max_chars: int,
    ) -> None:
        """Set up the rater.

        Args:
            build_llm: Builds the model service, once per rating.
            instructions: The question, from prompts/novelty.md.
            timeout: Seconds to wait for the model.
            message_max_chars: The most of each message the model reads.
        """
        self._build_llm = build_llm
        self._instructions = instructions
        self._timeout = timeout
        self._message_max_chars = message_max_chars

    def rate_novelty(self, answer: str, recent: list[SentMessage]) -> float:
        """Ask the model how likely the answer tells the user something new.

        Args:
            answer: The run's final answer.
            recent: Messages already sent for the task, newest first.

        Returns:
            The model's probability, kept between 0 and 1.
        """
        response = self._build_llm().generate_response(
            self._instructions,
            _build_state(answer, recent, self._message_max_chars),
            NoveltyScore,
            model=None,
            timeout=self._timeout,
        )
        return min(1.0, max(0.0, response.output.novelty))


def _build_state(answer: str, recent: list[SentMessage], max_chars: int) -> str:
    """Write what a rater reads: the earlier messages, then the new one.

    Args:
        answer: The run's final answer.
        recent: Messages already sent for the task, newest first.
        max_chars: The most of each message to keep.

    Returns:
        The text to rate.
    """
    earlier = format_messages(recent, max_chars)
    return (
        f"[Earlier messages, newest first]\n{earlier}\n\n"
        f"[New message]\n{answer[:max_chars]}"
    )

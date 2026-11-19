"""Fakes shared by the guard tests."""

from __future__ import annotations

from agent.decider import DeciderError, DeciderRequest, DeciderResponse, NoulAnswer
from agent.llm_service import LLMService
from agent.providers import ChatResponse, Message
from agent.tool_registry import ToolSchema


class FakeDecider:
    """Answer with fixed scores, or fail, and keep every request."""

    def __init__(
        self, scores: dict[str, float], error: DeciderError | None = None
    ) -> None:
        """Set the answers.

        Args:
            scores: The probability of yes for each question name.
            error: Raised instead of answering, if given.
        """
        self.scores = scores
        self.error = error
        self.requests: list[DeciderRequest] = []

    def ask_questions(self, request: DeciderRequest) -> DeciderResponse:
        """Record the request, then answer or fail.

        Args:
            request: The state and the questions.

        Returns:
            One yes/no answer for each score.

        Raises:
            DeciderError: If an error was given.
        """
        self.requests.append(request)
        if self.error:
            raise self.error
        answers = {
            name: NoulAnswer(type="noul", noul=score)
            for name, score in self.scores.items()
        }
        return DeciderResponse(model="fake", answers=answers)


class FakeLLM:
    """Reply with fixed text, and keep every call's system prompt and messages."""

    build_user_message = staticmethod(LLMService.build_user_message)

    def __init__(self, text: str) -> None:
        """Set the reply.

        Args:
            text: The text of every reply.
        """
        self.text = text
        self.calls: list[tuple[str | None, list[Message]]] = []

    def send_chat(
        self,
        messages: list[Message],
        system: str | None = None,
        tools: list[ToolSchema] | None = None,
    ) -> ChatResponse:
        """Record the call, then reply with the fixed text.

        Args:
            messages: The conversation.
            system: The system instruction.
            tools: Tools the model may call. Ignored.

        Returns:
            The fixed reply.
        """
        self.calls.append((system, messages))
        return ChatResponse(text=self.text)

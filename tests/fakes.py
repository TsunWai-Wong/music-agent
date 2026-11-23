"""Fakes shared by the guard and scheduler tests."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from agent.decider import (
    DeciderError,
    DeciderRequest,
    DeciderResponse,
    NoulAnswer,
    ScoreAnswer,
    ScoreQuestion,
)
from agent.llm_service import LLMService
from agent.providers import ChatResponse, Message
from agent.tool_registry import ToolSchema
from scheduler import RunResult, SentMessage


class FakeDecider:
    """Answer with fixed scores, or fail, and keep every request."""

    def __init__(
        self,
        scores: dict[str, float],
        error: DeciderError | None = None,
        ratings: dict[str, float] | None = None,
    ) -> None:
        """Set the answers.

        Args:
            scores: The probability of yes for each yes/no question name.
            error: Raised instead of answering, if given.
            ratings: The score for each score question name.
        """
        self.scores = scores
        self.error = error
        self.ratings = ratings or {}
        self.requests: list[DeciderRequest] = []

    def ask_questions(self, request: DeciderRequest) -> DeciderResponse:
        """Record the request, then answer or fail.

        Args:
            request: The state and the questions.

        Returns:
            One yes/no answer for each score, and one score answer for each
            rating, with the question's levels as its legend.

        Raises:
            DeciderError: If an error was given.
        """
        self.requests.append(request)
        if self.error:
            raise self.error
        answers: dict[str, NoulAnswer | ScoreAnswer] = {
            name: NoulAnswer(type="noul", noul=score)
            for name, score in self.scores.items()
        }
        for name, score in self.ratings.items():
            question = request.questions[name]
            assert isinstance(question, ScoreQuestion)
            legend = {str(level): text for level, text in enumerate(question.criteria)}
            answers[name] = ScoreAnswer(type="score", score=score, legend=legend)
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
        text_format: type[BaseModel] | None = None,
    ) -> ChatResponse:
        """Record the call, then reply with the fixed text.

        Args:
            messages: The conversation.
            system: The system instruction.
            tools: Tools the model may call. Ignored.
            text_format: The required answer shape. Ignored.

        Returns:
            The fixed reply.
        """
        self.calls.append((system, messages))
        return ChatResponse(text=self.text)


class FakeStore:
    """Keeps the scheduler's state in memory, the way PostgresStore does."""

    def __init__(self) -> None:
        """Start with no runs and no state."""
        self.claimed: set[tuple[str, datetime]] = set()
        self.statuses: dict[tuple[str, datetime], str] = {}
        self.seen: dict[str, set[str]] = {}
        self.snapshots: dict[str, dict[str, str]] = {}
        self.messages: dict[str, list[SentMessage]] = {}

    def claim_run(self, task_id: str, scheduled_for: datetime) -> bool:
        """Take a fire the first time only. Leases are left out.

        Args:
            task_id: The task.
            scheduled_for: When the fire was scheduled.

        Returns:
            True the first time, False after that.
        """
        key = (task_id, scheduled_for)
        if key in self.claimed:
            return False
        self.claimed.add(key)
        return True

    def finish_run(self, task_id: str, scheduled_for: datetime, status: str) -> None:
        """Keep a run's status.

        Args:
            task_id: The task.
            scheduled_for: When the fire was scheduled.
            status: The run's status.
        """
        self.statuses[(task_id, scheduled_for)] = status

    def get_last_status(self, task_id: str, before: datetime) -> str | None:
        """Get the status of the task's last finished run before a fire.

        Args:
            task_id: The task.
            before: The fire's scheduled time.

        Returns:
            The status, or None if no earlier run finished.
        """
        earlier = [
            (when, status)
            for (owner, when), status in self.statuses.items()
            if owner == task_id and when < before
        ]
        return max(earlier)[1] if earlier else None

    def get_recent_messages(self, task_id: str, limit: int) -> list[SentMessage]:
        """Get the messages most recently sent for a task.

        Args:
            task_id: The task.
            limit: How many to get.

        Returns:
            The messages, newest first.
        """
        return list(reversed(self.messages.get(task_id, [])))[:limit]

    def get_seen_keys(self, task_id: str, keys: list[str]) -> set[str]:
        """Find which item keys the task has seen before.

        Args:
            task_id: The task.
            keys: Normalized item URLs.

        Returns:
            The keys among them that are saved.
        """
        return set(keys) & self.seen.get(task_id, set())

    def get_snapshot(self, task_id: str, url: str) -> str | None:
        """Get the text a task saved for one page.

        Args:
            task_id: The task.
            url: The page's normalized URL.

        Returns:
            The text, or None if the task never read the page.
        """
        return self.snapshots.get(task_id, {}).get(url)

    def save_result(self, task_id: str, result: RunResult, now: datetime) -> None:
        """Save what a run found.

        Args:
            task_id: The task.
            result: The seen keys, page texts and message to save.
            now: The current time.
        """
        self.seen.setdefault(task_id, set()).update(result.seen_keys)
        self.snapshots.setdefault(task_id, {}).update(result.snapshots)
        if result.message:
            sent = SentMessage(
                subject=result.message.subject,
                body=result.message.body,
                sent_at=now,
            )
            self.messages.setdefault(task_id, []).append(sent)


class ListChannel:
    """Keeps every message instead of sending it. Can be made to fail."""

    def __init__(self) -> None:
        """Start with no messages, and working."""
        self.messages: list[tuple[str, str]] = []
        self.fail = False

    def send_message(self, subject: str, body: str) -> None:
        """Keep one message, or fail if told to.

        Args:
            subject: The message subject.
            body: The message text.

        Raises:
            ConnectionError: The channel was told to fail.
        """
        if self.fail:
            raise ConnectionError("the channel is down")
        self.messages.append((subject, body))

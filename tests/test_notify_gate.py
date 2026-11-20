"""Tests for the notify gate and the novelty raters."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import cast

import pytest
from pydantic import BaseModel

from agent.agent import Agent
from agent.decider import Decider, NoulQuestion
from agent.event_store import EventStore, RunState
from agent.llm_service import LLMService
from agent.middleware import CONTINUE, Inject, MiddlewareRegistry
from agent.models import StructuredResponse
from agent.prompts import PromptRegistry
from agent.session import Session
from agent.tool_registry import ToolRegistry
from scheduler import (
    DeciderNovelty,
    LLMNovelty,
    Notify,
    NotifyGate,
    NoveltyScore,
    RunFailed,
    SentMessage,
    read_send_decision,
)
from src.config import Settings
from tests.fakes import FakeDecider, FakeLLM

_SENT_AT = datetime(2026, 11, 19, 9, 0, tzinfo=timezone.utc)
_RECENT = [SentMessage(subject="tour", body="Tour announced", sent_at=_SENT_AT)]


class _FixedRater:
    """Gives every answer the same novelty score, and keeps every call."""

    def __init__(self, score: float) -> None:
        """Set the score.

        Args:
            score: The novelty score of every answer.
        """
        self._score = score
        self.calls: list[tuple[str, list[SentMessage]]] = []

    def rate_novelty(self, answer: str, recent: list[SentMessage]) -> float:
        """Keep the call and return the fixed score.

        Args:
            answer: The run's answer.
            recent: Earlier messages.

        Returns:
            The fixed score.
        """
        self.calls.append((answer, recent))
        return self._score


class _FakeStructuredLLM:
    """Returns a fixed structured response."""

    def __init__(self, output: BaseModel) -> None:
        """Set the response.

        Args:
            output: The validated output of every call.
        """
        self._output = output

    def generate_response[T: BaseModel](
        self,
        system: str,
        prompt: str,
        response_model: type[T],
        *,
        model: str | None,
        timeout: float,
    ) -> StructuredResponse[T]:
        """Return the fixed output.

        Args:
            system: The system text. Ignored.
            prompt: The user text. Ignored.
            response_model: The output type. Ignored.
            model: The model. Ignored.
            timeout: The timeout. Ignored.

        Returns:
            The fixed output.
        """
        return StructuredResponse(
            output=cast(T, self._output), model="fake", usage=None
        )


@pytest.fixture
def prompts() -> PromptRegistry:
    """Return the real prompts.

    Returns:
        The prompt registry.
    """
    return PromptRegistry(Settings().prompts_dir)


def _make_gate(
    prompts: PromptRegistry, notify: Notify, score: float
) -> tuple[NotifyGate, _FixedRater]:
    """Build a gate with a fixed rater, a threshold of 0.5 and one message.

    Args:
        prompts: The prompt registry.
        notify: The task's notify rule.
        score: The rater's novelty score.

    Returns:
        The gate and its rater.
    """
    rater = _FixedRater(score)
    return NotifyGate(notify, _RECENT, rater, 0.5, prompts, 2000), rater


def _end_run(gate: NotifyGate, answer: str) -> EventStore:
    """Run the gate's end-of-run seam on a new run.

    Args:
        gate: The gate.
        answer: The run's answer.

    Returns:
        The run's log.
    """
    state = RunState.begin_run("Check the tour.")
    assert gate.on_run_end(state, answer) is CONTINUE
    return state.event_store


def test_gate_tells_the_agent_its_rule_and_history(prompts: PromptRegistry) -> None:
    """At the start, the agent gets the rule and the earlier messages."""
    gate, _ = _make_gate(prompts, "when_new", 0.9)

    decision = gate.on_run_start(RunState.begin_run("Check."), "Check.")

    assert isinstance(decision, Inject)
    assert "only if it tells" in decision.message
    assert "[2026-11-19 09:00 UTC] tour\nTour announced" in decision.message


def test_gate_leaves_sub_agents_alone(prompts: PromptRegistry) -> None:
    """A sub-agent's run gets no rule and makes no decision."""
    gate, rater = _make_gate(prompts, "when_new", 0.9)
    child = RunState.begin_run("Check.").create_child("Look up dates.")

    assert gate.on_run_start(child, "Look up dates.") is CONTINUE
    assert gate.on_run_end(child, "Dates") is CONTINUE
    assert rater.calls == []
    assert child.event_store.get_last_event("notify_decided") is None


def test_always_sends_without_a_rating(prompts: PromptRegistry) -> None:
    """An always task is sent, and its answer is not rated."""
    gate, rater = _make_gate(prompts, "always", 0.0)

    events = _end_run(gate, "Top 10 songs")

    assert read_send_decision(events) is True
    assert rater.calls == []


@pytest.mark.parametrize(("score", "sent"), [(0.9, True), (0.5, True), (0.2, False)])
def test_when_new_sends_from_the_threshold(
    prompts: PromptRegistry, score: float, sent: bool
) -> None:
    """A when_new answer is sent when its novelty reaches the threshold.

    Args:
        prompts: The prompt registry.
        score: The answer's novelty score.
        sent: Whether it must be sent.
    """
    gate, rater = _make_gate(prompts, "when_new", score)

    events = _end_run(gate, "New dates in Taipei")

    assert read_send_decision(events) is sent
    assert rater.calls == [("New dates in Taipei", _RECENT)]
    event = events.get_last_event("notify_decided")
    assert event is not None
    assert event.data["novelty"] == score


def test_log_without_a_decision_fails() -> None:
    """A run that no gate judged can't be sent or skipped."""
    with pytest.raises(RunFailed, match="no notify decision"):
        read_send_decision(EventStore())


def test_gate_runs_inside_the_agent(prompts: PromptRegistry) -> None:
    """In a real run, the rule comes before the prompt, and the answer is judged."""
    llm = FakeLLM("Nothing new about the tour.")
    gate, _ = _make_gate(prompts, "when_new", 0.1)
    middleware = MiddlewareRegistry().register_middleware(gate)
    agent = Agent(
        Settings(),
        ToolRegistry(),
        cast(LLMService, llm),
        "Be brief.",
        middleware=middleware,
    )
    session = Session.begin_session()

    answer = agent.run_loop("Check the tour.", session=session)

    [(_, messages)] = llm.calls
    assert [message.text for message in messages][-1] == "Check the tour."
    assert "[Scheduled task]" in (messages[0].text or "")
    assert answer == "Nothing new about the tour."
    assert read_send_decision(session.event_store) is False


def test_decider_rates_the_new_message(prompts: PromptRegistry) -> None:
    """The decider reads the earlier messages, then the new one."""
    decider = FakeDecider({"novelty": 0.7})
    rater = DeciderNovelty(cast(Decider, decider), prompts.get_prompt("novelty"), 9)

    score = rater.rate_novelty("New dates in Taipei", _RECENT)

    assert score == 0.7
    [request] = decider.requests
    assert request.state.startswith("[Earlier messages, newest first]\n")
    assert "Tour anno" in request.state
    assert "Tour announced" not in request.state
    assert request.state.endswith("[New message]\nNew dates")
    question = request.questions["novelty"]
    assert isinstance(question, NoulQuestion)
    assert question.instructions == prompts.get_prompt("novelty")


def test_decider_without_an_answer_fails(prompts: PromptRegistry) -> None:
    """A response with no novelty answer is an error."""
    rater = DeciderNovelty(
        cast(Decider, FakeDecider({})), prompts.get_prompt("novelty"), 2000
    )

    with pytest.raises(RunFailed, match="no novelty answer"):
        rater.rate_novelty("New dates", _RECENT)


@pytest.mark.parametrize(("raw", "kept"), [(0.6, 0.6), (1.7, 1.0), (-0.2, 0.0)])
def test_model_score_stays_between_zero_and_one(
    prompts: PromptRegistry, raw: float, kept: float
) -> None:
    """The model's score is kept between 0 and 1.

    Args:
        prompts: The prompt registry.
        raw: The score the model gives.
        kept: The score the rater returns.
    """
    llm = _FakeStructuredLLM(NoveltyScore(novelty=raw))
    rater = LLMNovelty(
        lambda: cast(LLMService, llm), prompts.get_prompt("novelty"), 30.0, 2000
    )

    assert rater.rate_novelty("New dates", _RECENT) == kept

"""Tests for the grounding gate's code checks."""

import json

import pytest

from agent.event_store import TOOL_RESULT, RunState
from agent.guardrails import GroundingGate
from agent.middleware import CONTINUE
from agent.providers import Message


def _add_result(state: RunState, output: str) -> str:
    """Record a tool result the way the sanitizer wraps it.

    Args:
        state: The run that got the result.
        output: The tool output.

    Returns:
        The result's evidence ID.
    """
    evidence_id = state.event_store.claim_evidence_id()
    text = f'<tool_result id="{evidence_id}">\n{output}\n</tool_result>'
    state.record_message(
        TOOL_RESULT, Message(role="tool", text=text), evidence_id=evidence_id
    )
    return evidence_id


def _check_claim(
    state: RunState, claim_type: str, sources: list[str], text: str = "x"
) -> tuple[str, int]:
    """Run the gate on a one-claim answer.

    Args:
        state: The current run.
        claim_type: The claim's type.
        sources: The claim's sources.
        text: The claim's text.

    Returns:
        The verdict and the step that decided it.
    """
    claim = {"text": text, "type": claim_type, "sources": sources}
    answer = json.dumps({"claims": [claim]})

    assert GroundingGate().on_model_stop(state, answer) == CONTINUE

    event = state.get_last_event("grounding_checked")
    assert event is not None
    assert event.data["claim_type"] == claim_type
    return event.key, event.data["step"]


@pytest.mark.parametrize(
    ("claim_type", "output", "verdict", "step"),
    [
        ("fact", '{"items": []}', "code_passed", 2),
        ("action", '{"items": ["added"]}', "code_passed", 3),
        ("action", "Error: no active device", "action_not_done", 3),
        ("action", "Refused: blocked by policy", "action_not_done", 3),
    ],
)
def test_claim_citing_one_result(
    claim_type: str, output: str, verdict: str, step: int
) -> None:
    """A cited result passes, unless an action cites only a failure.

    Args:
        claim_type: The claim's type.
        output: The cited tool output.
        verdict: The expected verdict.
        step: The step expected to decide it.
    """
    state = RunState.begin_run("q")
    evidence_id = _add_result(state, output)

    assert _check_claim(state, claim_type, [evidence_id]) == (verdict, step)


def test_saved_without_a_tool_is_no_source() -> None:
    """Trace c517ed8c: the agent said it saved, but called no tool."""
    state = RunState.begin_run("take note that my favorite artist is avril")

    verdict = _check_claim(
        state, "action", [], "Got it! I've saved Avril Lavigne as your favorite."
    )

    assert verdict == ("no_source", 1)


def test_unknown_id_is_bad_source() -> None:
    """E99 was never given out in this session."""
    state = RunState.begin_run("q")
    evidence_id = _add_result(state, "found it")

    assert _check_claim(state, "fact", [evidence_id, "E99"]) == ("bad_source", 2)


def test_greeting_needs_no_grounding() -> None:
    """Chat needs no source."""
    state = RunState.begin_run("hi")

    assert _check_claim(state, "chat", [], "Hi!") == ("no_grounding_needed", 1)


def test_action_from_an_earlier_run_is_not_done() -> None:
    """An action must cite a result from this run."""
    first = RunState.begin_run("add it")
    evidence_id = _add_result(first, "added")
    second = RunState.begin_run("did you add it?", event_store=first.event_store)

    assert _check_claim(second, "action", [evidence_id]) == ("action_not_done", 3)


def test_plain_text_is_skipped() -> None:
    """An answer that is not claims is not checked."""
    state = RunState.begin_run("q")

    assert GroundingGate().on_model_stop(state, "Hi there!") == CONTINUE
    assert state.has_event("grounding_skipped")
    assert not state.has_event("grounding_checked")

"""Tests for the grounding gate's code checks and its decider step."""

import json

import pytest

from agent.decider import DeciderError, DeciderErrorKind
from agent.event_store import TOOL_RESULT, RunState
from agent.guardrails import GroundingGate
from agent.middleware import CONTINUE, Inject, Stop
from agent.prompts import PromptRegistry
from agent.providers import Message
from src.config import Settings
from tests.fakes import FakeDecider


@pytest.fixture
def settings() -> Settings:
    """Return the settings with a pass threshold of 0.75.

    Returns:
        The settings.
    """
    return Settings().model_copy(update={"grounding_pass_threshold": 0.75})


def _make_gate(settings: Settings, decider: FakeDecider | None = None) -> GroundingGate:
    """Build a gate with the repo's prompts.

    Args:
        settings: Application settings.
        decider: The fake decider. None skips the decider step.

    Returns:
        The gate.
    """
    return GroundingGate(settings, PromptRegistry(settings.prompts_dir), decider)


def _write_answer(*claims: tuple[str, str, list[str]]) -> str:
    """Write an answer as claims.

    Args:
        *claims: Each claim's text, type and sources.

    Returns:
        The answer as JSON.
    """
    return json.dumps(
        {
            "claims": [
                {"text": text, "type": claim_type, "sources": sources}
                for text, claim_type, sources in claims
            ]
        }
    )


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
    answer = _write_answer((text, claim_type, sources))

    assert _make_gate(Settings()).on_model_stop(state, answer) == CONTINUE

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


def test_plain_text_is_skipped(settings: Settings) -> None:
    """An answer that is not claims is not checked."""
    state = RunState.begin_run("q")

    assert _make_gate(settings).on_model_stop(state, "Hi there!") == CONTINUE
    assert state.has_event("grounding_skipped")
    assert not state.has_event("grounding_checked")


@pytest.mark.parametrize(
    ("score", "verdict"),
    [
        (2.0, "supported"),
        (1.5, "supported"),
        (1.4, "not_supported"),
        (0.6, "not_supported"),
        (0.4, "contradicted"),
    ],
)
def test_decider_rates_code_passed_claim(
    settings: Settings, score: float, verdict: str
) -> None:
    """A score at the threshold passes, and a lower one gets the nearer level.

    Args:
        settings: Application settings.
        score: The decider's score, from 0 to 2.
        verdict: The expected verdict.
    """
    state = RunState.begin_run("q")
    evidence_id = _add_result(state, "lyrics")
    decider = FakeDecider({}, ratings={"claim_0": score})

    answer = _write_answer(("「笑罵由人」", "fact", [evidence_id]))
    _make_gate(settings, decider).on_model_stop(state, answer)

    event = state.get_last_event("grounding_checked")
    assert event is not None
    assert (event.key, event.data["step"], event.data["score"]) == (verdict, 4, score)


def test_one_request_rates_only_code_passed_claims(settings: Settings) -> None:
    """Only code_passed claims are asked, with their cited results cut to the limit."""
    settings = settings.model_copy(update={"grounding_result_max_chars": 5})
    state = RunState.begin_run("q")
    lyrics = _add_result(state, "abcdefgh")
    _add_result(state, "not cited")
    decider = FakeDecider({}, ratings={"claim_1": 2.0})

    answer = _write_answer(("Hi!", "chat", []), ("「abc」", "fact", [lyrics]))
    _make_gate(settings, decider).on_model_stop(state, answer)

    [request] = decider.requests
    assert request.state == f"[Result {lyrics}]\nabcde"
    assert list(request.questions) == ["claim_1"]
    question = request.questions["claim_1"]
    assert question.type == "score"
    assert question.criteria == ["contradicted", "not supported", "supported"]
    assert "Type: fact" in question.instructions
    assert f"Cites: {lyrics}" in question.instructions
    assert "Claim: 「abc」" in question.instructions
    verdicts = [e.key for e in state.list_events("grounding_checked")]
    assert verdicts == ["no_grounding_needed", "supported"]


def test_no_request_without_code_passed_claims(settings: Settings) -> None:
    """The decider is not asked when no claim passed the code checks."""
    decider = FakeDecider({})

    answer = _write_answer(("Hi!", "chat", []), ("Saved.", "action", []))
    _make_gate(settings, decider).on_model_stop(RunState.begin_run("hi"), answer)

    assert decider.requests == []


@pytest.mark.parametrize(
    "error",
    [
        DeciderError(
            DeciderErrorKind.TIMEOUT,
            "The decider did not answer in time.",
            retryable=False,
        ),
        None,
    ],
)
def test_decider_failure_keeps_code_passed(
    settings: Settings, error: DeciderError | None, caplog: pytest.LogCaptureFixture
) -> None:
    """A decider error or a missing answer is logged, and claims stay code_passed.

    Args:
        settings: Application settings.
        error: The decider's error. None gives no answer instead.
        caplog: Captures the warning.
    """
    state = RunState.begin_run("q")
    evidence_id = _add_result(state, "lyrics")

    answer = _write_answer(("「笑罵由人」", "fact", [evidence_id]))
    _make_gate(settings, FakeDecider({}, error)).on_model_stop(state, answer)

    assert state.has_event("grounding_check_failed")
    assert "grounding check failed" in caplog.text
    event = state.get_last_event("grounding_checked")
    assert event is not None
    assert (event.key, event.data["step"]) == ("code_passed", 2)


def test_enforced_gate_passes_grounded_answer(settings: Settings) -> None:
    """With every claim passing, enforcement lets the answer through."""
    settings = settings.model_copy(update={"grounding_enforce": True})
    answer = _write_answer(("Hi!", "chat", []))

    gate = _make_gate(settings)

    assert gate.on_model_stop(RunState.begin_run("hi"), answer) == CONTINUE


def test_failed_claims_go_back_then_are_left_out(settings: Settings) -> None:
    """A failed claim goes back once, then is left out with a note."""
    settings = settings.model_copy(
        update={"grounding_enforce": True, "grounding_max_rounds": 1}
    )
    gate = _make_gate(settings)
    state = RunState.begin_run("hi")
    answer = _write_answer(("Hi!", "chat", []), ("Saved.", "action", []))

    first = gate.on_model_stop(state, answer)
    second = gate.on_model_stop(state, answer)

    assert isinstance(first, Inject)
    assert '- "Saved.": no_source' in first.message
    assert "Hi!" not in first.message
    assert "type" not in first.message
    note = PromptRegistry(settings.prompts_dir).get_prompt("grounding_removed")
    assert second == Stop(f"Hi!\n{note}")
    rounds = [e.data["round"] for e in state.list_events("grounding_checked")]
    assert rounds == [1, 1, 2, 2]


def test_last_step_leaves_failed_claims_out(settings: Settings) -> None:
    """With no step left, failed claims are left out even with rounds left."""
    settings = settings.model_copy(
        update={"grounding_enforce": True, "grounding_max_rounds": 2}
    )
    state = RunState.begin_run("hi")
    state.append_event("before_model", "last_step")
    answer = _write_answer(("Hi!", "chat", []), ("Saved.", "action", []))

    decision = _make_gate(settings).on_model_stop(state, answer)

    note = PromptRegistry(settings.prompts_dir).get_prompt("grounding_removed")
    assert decision == Stop(f"Hi!\n{note}")
    assert not state.has_event("grounding_sent_back")

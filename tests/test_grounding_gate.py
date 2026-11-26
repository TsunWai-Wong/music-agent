"""Tests for the grounding gate's code checks and its decider step."""

import json
from pathlib import Path

import pytest

from agent.answer import ClaimStart
from agent.decider import DeciderError, DeciderErrorKind
from agent.event_store import AGENT_MESSAGE, TOOL_RESULT, RunState
from agent.guardrails import GroundingGate
from agent.middleware import CONTINUE, Inject, Stop
from agent.models import JsonObject
from agent.prompts import PromptRegistry
from agent.providers import Message, ToolCall, ToolResult
from src.config import Settings
from tests.fakes import FakeDecider


@pytest.fixture
def settings() -> Settings:
    """Return the settings with enforcement off.

    Returns:
        The settings.
    """
    return Settings().model_copy(update={"grounding_enforce": False})


def _read_list(settings: Settings, name: str) -> dict[str, str]:
    """Read a prompt made of "name: text" lines.

    Args:
        settings: Application settings.
        name: The prompt's name.

    Returns:
        Each line's text, by its name, in file order.
    """
    text = PromptRegistry(settings.prompts_dir).get_prompt(name)
    pairs = (line.split(": ", 1) for line in text.splitlines())
    return {key: value for key, value in pairs}


def _make_gate(settings: Settings, decider: FakeDecider | None = None) -> GroundingGate:
    """Build a gate with the repo's prompts.

    Args:
        settings: Application settings.
        decider: The fake decider. None skips the decider step.

    Returns:
        The gate.
    """
    return GroundingGate(settings, PromptRegistry(settings.prompts_dir), decider)


def _write_answer(
    *claims: tuple[str, bool, list[str]], starts: list[ClaimStart] | None = None
) -> str:
    """Write an answer as claims.

    Args:
        *claims: Each claim's text, fact_included and sources.
        starts: Each claim's starts. None puts each claim on its own line.

    Returns:
        The answer as JSON.
    """
    breaks = starts or ["line"] * len(claims)
    return json.dumps(
        {
            "claims": [
                {"starts": start, "text": text, "fact_included": fact, "sources": s}
                for start, (text, fact, s) in zip(breaks, claims, strict=True)
            ]
        }
    )


def _add_result(
    state: RunState,
    output: str,
    name: str = "web_search",
    arguments: JsonObject | None = None,
) -> str:
    """Record a tool call and its result the way the agent does.

    Args:
        state: The run that got the result.
        output: The tool output.
        name: The tool's name.
        arguments: The call's arguments.

    Returns:
        The result's evidence ID.
    """
    evidence_id = state.event_store.claim_evidence_id()
    call = ToolCall(id=f"call_{evidence_id}", name=name, arguments=arguments or {})
    state.record_message(AGENT_MESSAGE, Message(role="assistant", tool_calls=[call]))
    text = f'<tool_result id="{evidence_id}">\n{output}\n</tool_result>'
    result = ToolResult(call_id=call.id, name=name, output=output)
    state.record_message(
        TOOL_RESULT,
        Message(role="tool", text=text, tool_result=result),
        key=name,
        call_id=call.id,
        evidence_id=evidence_id,
    )
    return evidence_id


def _check_claim(
    state: RunState, fact_included: bool, sources: list[str], text: str = "x"
) -> tuple[str, int]:
    """Run the gate on a one-claim answer.

    Args:
        state: The current run.
        fact_included: Whether the claim states a fact.
        sources: The claim's sources.
        text: The claim's text.

    Returns:
        The verdict and the step that decided it.
    """
    answer = _write_answer((text, fact_included, sources))
    settings = Settings().model_copy(update={"grounding_enforce": False})

    assert _make_gate(settings).on_model_stop(state, answer) == CONTINUE

    event = state.get_last_event("grounding_checked")
    assert event is not None
    assert event.data["fact_included"] == fact_included
    return event.key, event.data["step"]


@pytest.mark.parametrize("output", ['{"items": []}', "Error: no active device"])
def test_claim_citing_one_result(output: str) -> None:
    """A fact that cites a result from this session passes the code checks.

    Args:
        output: The cited tool output.
    """
    state = RunState.begin_run("q")
    evidence_id = _add_result(state, output)

    assert _check_claim(state, True, [evidence_id]) == ("code_passed", 2)


def test_saved_without_a_tool_is_no_source() -> None:
    """Trace c517ed8c: the agent said it saved, but called no tool."""
    state = RunState.begin_run("take note that my favorite artist is avril")

    verdict = _check_claim(
        state, True, [], "Got it! I've saved Avril Lavigne as your favorite."
    )

    assert verdict == ("no_source", 1)


def test_unknown_id_is_bad_source() -> None:
    """E99 was never given out in this session."""
    state = RunState.begin_run("q")
    evidence_id = _add_result(state, "found it")

    assert _check_claim(state, True, [evidence_id, "E99"]) == ("bad_source", 2)


def test_greeting_needs_no_grounding() -> None:
    """Chat needs no source."""
    state = RunState.begin_run("hi")

    assert _check_claim(state, False, [], "Hi!") == ("no_grounding_needed", 1)


def test_plain_text_is_skipped(settings: Settings) -> None:
    """An answer that is not claims is not checked."""
    state = RunState.begin_run("q")

    assert _make_gate(settings).on_model_stop(state, "Hi there!") == CONTINUE
    assert state.has_event("grounding_skipped")
    assert not state.has_event("grounding_checked")


@pytest.mark.parametrize("verdict", ["supported", "no_fact", "not_found", "not_done"])
def test_decider_picks_an_option(settings: Settings, verdict: str) -> None:
    """The option the decider picks is the claim's verdict.

    Args:
        settings: Application settings.
        verdict: The option the decider picks.
    """
    state = RunState.begin_run("q")
    evidence_id = _add_result(state, "lyrics")
    decider = FakeDecider({}, choices={"claim_0": verdict})

    answer = _write_answer(("「笑罵由人」", True, [evidence_id]))
    _make_gate(settings, decider).on_model_stop(state, answer)

    event = state.get_last_event("grounding_checked")
    assert event is not None
    assert (event.key, event.data["step"], event.data["probability"]) == (
        verdict,
        3,
        0.8,
    )


def test_one_request_rates_only_code_passed_claims(settings: Settings) -> None:
    """Only code_passed claims are asked. Each result shows its call and is cut."""
    settings = settings.model_copy(update={"grounding_result_max_chars": 5})
    state = RunState.begin_run("q")
    lyrics = _add_result(state, "abcdefgh", "fetch_webpage", {"url": "x"})
    other = _add_result(state, "not cited")
    decider = FakeDecider({}, choices={"claim_1": "supported"})

    answer = _write_answer(("Hi!", False, []), ("「abc」", True, [lyrics]))
    _make_gate(settings, decider).on_model_stop(state, answer)

    [request] = decider.requests
    assert request.state == (
        f'[Result {lyrics}]\nCall: fetch_webpage {{"url": "x"}}\nOutput: abcde\n\n'
        f"[Result {other}]\nCall: web_search {{}}\nOutput: not c"
    )
    assert list(request.questions) == ["claim_1"]
    question = request.questions["claim_1"]
    assert question.type == "choice"
    assert question.criteria == _read_list(settings, "grounding_options")
    assert f"Cites: {lyrics}" in question.instructions
    assert "Claim: 「abc」" in question.instructions
    verdicts = [e.key for e in state.list_events("grounding_checked")]
    assert verdicts == ["no_grounding_needed", "supported"]


def test_no_request_without_code_passed_claims(settings: Settings) -> None:
    """The decider is not asked when no claim passed the code checks."""
    decider = FakeDecider({})

    answer = _write_answer(("Hi!", False, []), ("Saved.", True, []))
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

    answer = _write_answer(("「笑罵由人」", True, [evidence_id]))
    _make_gate(settings, FakeDecider({}, error)).on_model_stop(state, answer)

    assert state.has_event("grounding_check_failed")
    assert "grounding check failed" in caplog.text
    event = state.get_last_event("grounding_checked")
    assert event is not None
    assert (event.key, event.data["step"]) == ("code_passed", 2)


def test_enforced_gate_passes_grounded_answer(settings: Settings) -> None:
    """With every claim passing, enforcement lets the answer through."""
    settings = settings.model_copy(update={"grounding_enforce": True})
    answer = _write_answer(("Hi!", False, []))

    gate = _make_gate(settings)

    assert gate.on_model_stop(RunState.begin_run("hi"), answer) == CONTINUE


def test_failed_claims_go_back_then_are_left_out(settings: Settings) -> None:
    """A failed claim goes back once, then is left out with a note."""
    settings = settings.model_copy(
        update={"grounding_enforce": True, "grounding_max_rounds": 1}
    )
    gate = _make_gate(settings)
    state = RunState.begin_run("hi")
    answer = _write_answer(("Hi!", False, []), ("Saved.", True, []))

    first = gate.on_model_stop(state, answer)
    second = gate.on_model_stop(state, answer)

    assert isinstance(first, Inject)
    fix = _read_list(settings, "grounding_fixes")["no_source"]
    assert f'- "Saved.": {fix}' in first.message
    assert "Hi!" not in first.message
    assert "no_source" not in first.message
    note = PromptRegistry(settings.prompts_dir).get_prompt("grounding_removed")
    assert second == Stop(f"Hi!\n\n{note}")
    rounds = [e.data["round"] for e in state.list_events("grounding_checked")]
    assert rounds == [1, 1, 2, 2]


def test_last_step_leaves_failed_claims_out(settings: Settings) -> None:
    """With no step left, failed claims are left out even with rounds left."""
    settings = settings.model_copy(
        update={"grounding_enforce": True, "grounding_max_rounds": 2}
    )
    state = RunState.begin_run("hi")
    state.append_event("before_model", "last_step")
    answer = _write_answer(("Hi!", False, []), ("Saved.", True, []))

    decision = _make_gate(settings).on_model_stop(state, answer)

    note = PromptRegistry(settings.prompts_dir).get_prompt("grounding_removed")
    assert decision == Stop(f"Hi!\n\n{note}")
    assert not state.has_event("grounding_sent_back")


def test_left_out_item_takes_its_description(settings: Settings) -> None:
    """A failed list item's description goes too, and the layout stays."""
    settings = settings.model_copy(update={"grounding_enforce": True})
    state = RunState.begin_run("hi")
    state.append_event("before_model", "last_step")
    answer = _write_answer(
        ("Here are two:", False, []),
        ("1. Artist A", True, []),
        ("– dreamy shoegaze.", False, []),
        ("2. Artist B", False, []),
        ("Want more?", False, []),
        starts=["paragraph", "paragraph", "inline", "line", "paragraph"],
    )

    decision = _make_gate(settings).on_model_stop(state, answer)

    note = PromptRegistry(settings.prompts_dir).get_prompt("grounding_removed")
    assert decision == Stop(f"Here are two:\n\n2. Artist B\n\nWant more?\n\n{note}")


def test_older_results_are_shown_only_when_cited(settings: Settings) -> None:
    """The decider reads this run's results and the older ones a claim cites."""
    first = RunState.begin_run("q1")
    cited = _add_result(first, "old cited")
    _add_result(first, "old other")
    second = RunState.begin_run("q2", event_store=first.event_store)
    _add_result(second, "new one")
    decider = FakeDecider({}, choices={"claim_0": "supported"})

    answer = _write_answer(("x", True, [cited]))
    _make_gate(settings, decider).on_model_stop(second, answer)

    [request] = decider.requests
    assert "old cited" in request.state
    assert "new one" in request.state
    assert "old other" not in request.state


def test_send_back_shows_only_the_picked_fix(settings: Settings) -> None:
    """A claim goes back with the fix for the option the decider picked."""
    settings = settings.model_copy(update={"grounding_enforce": True})
    state = RunState.begin_run("q")
    evidence_id = _add_result(state, "Torn by Natalie Imbruglia")
    decider = FakeDecider({}, choices={"claim_0": "wrong_source"})

    answer = _write_answer(("Torn by Natalie Imbruglia", True, [evidence_id]))
    decision = _make_gate(settings, decider).on_model_stop(state, answer)

    assert isinstance(decision, Inject)
    fixes = _read_list(settings, "grounding_fixes")
    assert f'- "Torn by Natalie Imbruglia": {fixes["wrong_source"]}' in decision.message
    assert fixes["not_found"] not in decision.message


def test_missing_fix_fails_at_start(settings: Settings, tmp_path: Path) -> None:
    """Every failing option needs a fix, or the gate does not start.

    Args:
        settings: Application settings.
        tmp_path: A folder for a copy of the prompts.
    """
    for path in settings.prompts_dir.glob("*.md"):
        (tmp_path / path.name).write_text(path.read_text())
    fixes = tmp_path / "grounding_fixes.md"
    lines = fixes.read_text().splitlines()
    fixes.write_text("\n".join(x for x in lines if not x.startswith("not_done:")))

    with pytest.raises(KeyError, match="not_done"):
        GroundingGate(settings, PromptRegistry(tmp_path), None)

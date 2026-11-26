"""Guardrails that check the model's answer."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import TYPE_CHECKING

from opentelemetry import trace

from ..answer import Claim, drop_claims, join_claims, parse_answer
from ..decider import (
    ChoiceAnswer,
    ChoiceQuestion,
    Decider,
    DeciderError,
    DeciderRequest,
)
from ..event_store import AGENT_MESSAGE, TOOL_RESULT, Event, RunState
from ..middleware import CONTINUE, Decision, Inject, Middleware, Pause, Stop
from ..providers import Message, ToolCall
from ..subagents import Mode, SubAgentRegistry, SubTask

if TYPE_CHECKING:
    from src.config import Settings

    from ..prompts import PromptRegistry

logger = logging.getLogger(__name__)


def hash_text(text: str) -> str:
    """Return a short hash of some text."""
    return hashlib.sha256((text or "").encode()).hexdigest()[:16]


class ReviewGate(Middleware):
    """Get a second opinion on the answer from a reviewer sub-agent."""

    APPROVED = "APPROVED"

    def __init__(self, settings: Settings, subagents: SubAgentRegistry) -> None:
        """Set up the gate.

        Args:
            settings: Application settings.
            subagents: Where the reviewer is registered.
        """
        self.subagents = subagents
        self.agent_name = settings.review_agent_name
        self.max_rounds = settings.review_max_rounds
        self.fail_open = settings.review_fail_open

    def on_model_stop(self, state: RunState, answer: str) -> Decision:
        """Review the answer, then pass it, send it back or ask a person."""
        # Bound to this exact answer: an old approval does not carry over.
        key = hash_text(answer)

        if state.has_event("review_passed", key=key):
            return CONTINUE

        # Hand off to a person rather than arguing forever.
        rounds = state.count_events("review_failed")
        if rounds >= self.max_rounds:
            return Pause(
                f"Review has rejected {rounds} drafts. Accept this answer as-is, "
                f"or redirect?\n\n{answer}",
                key=key,
            )

        brief = SubTask(
            task="Review the answer below against the original request.",
            context=f"[Original request]\n{state.task}",
            inputs={"answer": answer},
            success_criteria=(
                "Judge only whether the answer does what was asked, and whether "
                "anything in it is wrong or unsupported. Ignore style and length."
            ),
            returns=(
                f"Reply with exactly '{self.APPROVED}' on its own line if it "
                f"passes. Otherwise reply 'REJECTED:' followed by the specific "
                f"problems, each one actionable on its own."
            ),
        )

        try:
            result = self.subagents.start_agent(
                self.agent_name, brief, state, mode=Mode.BLOCKING
            ).get_result()
        except Exception as error:
            state.append_event(
                "on_model_stop", "review_errored", key=key, error=str(error)
            )
            logger.warning("reviewer unavailable: %s", error)
            return (
                CONTINUE if self.fail_open else Stop(f"Reviewer unavailable: {error}")
            )

        if not result.ok:
            state.append_event(
                "on_model_stop", "review_errored", key=key, error=result.error
            )
            return (
                CONTINUE if self.fail_open else Stop(f"Reviewer failed: {result.error}")
            )

        verdict = (result.text or "").strip()
        if verdict.upper().startswith(self.APPROVED):
            state.append_event("on_model_stop", "review_passed", key=key)
            return CONTINUE

        state.append_event("on_model_stop", "review_failed", key=key, comment=verdict)
        # The model does not know a reviewer exists, so this must stand alone.
        return Inject(
            f"A review of your answer found problems:\n\n{verdict}\n\n"
            f"Address them, then give your answer again."
        )


class GroundingGate(Middleware):
    """Check each claim with code, then with the decider, and log a verdict.

    The decider picks one option per claim from prompts/grounding_options.md.
    With enforcement on, each failed claim goes back to the model with the fix
    for its verdict. After the last round they are left out. See
    docs/tool_grounding.md.
    """

    # Set by _check_claim and the OK options. Every other verdict fails.
    PASSED = frozenset({"no_grounding_needed", "code_passed", "supported", "no_fact"})

    def __init__(
        self, settings: Settings, prompts: PromptRegistry, decider: Decider | None
    ) -> None:
        """Set up the gate.

        Args:
            settings: Application settings.
            prompts: Where the grounding prompts are read from.
            decider: Rates the claims that pass the code checks. None skips it.

        Raises:
            KeyError: A failing verdict has no fix in grounding_fixes.
        """
        self._prompts = prompts
        self._decider = decider
        self._result_max_chars = settings.grounding_result_max_chars
        self._enforce = settings.grounding_enforce
        self._max_rounds = settings.grounding_max_rounds
        self._options = self._read_list(prompts.get_prompt("grounding_options"))
        self._fixes = self._read_list(prompts.get_prompt("grounding_fixes"))
        failing = {"no_source", "bad_source", *self._options} - self.PASSED
        if missing := failing - set(self._fixes):
            raise KeyError(f"No fix for verdicts: {sorted(missing)}")

    def on_model_stop(self, state: RunState, answer: str) -> Decision:
        """Check every claim, then pass the answer, send it back or trim it.

        Args:
            state: The current run.
            answer: The model's final message.

        Returns:
            CONTINUE if enforcement is off or every claim passed. Inject with
            the failed claims while rounds and steps are left. Otherwise Stop,
            with the claims that drop_claims keeps and a note.
        """
        parsed = parse_answer(answer)
        if parsed is None:
            state.append_event("on_model_stop", "grounding_skipped")
            trace.get_current_span().add_event("grounding_skipped")
            return CONTINUE

        sent_back = state.count_events("grounding_sent_back")
        verdicts = self._check_claims(state, parsed.claims, sent_back + 1)
        checked = list(zip(parsed.claims, verdicts))
        failed = [
            (claim, verdict) for claim, verdict in checked if verdict not in self.PASSED
        ]
        if not self._enforce or not failed:
            return CONTINUE

        # No step is left to fix the claims on the last step.
        if sent_back < self._max_rounds and not state.has_event("last_step"):
            state.append_event(
                "on_model_stop", "grounding_sent_back", failed=len(failed)
            )
            lines = "\n".join(
                f'- "{claim.text}": {self._fixes[verdict]}' for claim, verdict in failed
            )
            return Inject(self._prompts.get_prompt("grounding_feedback", claims=lines))

        kept = drop_claims(parsed.claims, [v not in self.PASSED for v in verdicts])
        note = Claim(
            starts="paragraph",
            text=self._prompts.get_prompt("grounding_removed"),
            fact_included=False,
            sources=[],
        )
        return Stop(join_claims([*kept, note]))

    def _check_claims(
        self, state: RunState, claims: list[Claim], round_number: int
    ) -> list[str]:
        """Check each claim and log its verdict.

        Args:
            state: The current run.
            claims: The answer's claims.
            round_number: Which draft of the answer this is, from 1.

        Returns:
            Each claim's verdict, in order.
        """
        span = trace.get_current_span()
        session = {
            str(e.data["evidence_id"]): e
            for e in state.event_store.list_events(TOOL_RESULT)
            if "evidence_id" in e.data
        }
        checks = [self._check_claim(claim, set(session)) for claim in claims]
        passed = {
            index: claims[index]
            for index, (verdict, _) in enumerate(checks)
            if verdict == "code_passed"
        }
        answers = self._rate_claims(state, passed, session)
        verdicts = []
        for index, claim in enumerate(claims):
            verdict, step = checks[index]
            answer = answers.get(index)
            if answer is not None:
                verdict, step = answer.choice, 3
            event = state.append_event(
                "on_model_stop",
                "grounding_checked",
                key=verdict,
                verdict=verdict,
                step=step,
                probability=answer.probabilities.get(verdict) if answer else None,
                round=round_number,
                fact_included=claim.fact_included,
                claim=claim.text,
                sources=claim.sources,
            )
            span.add_event("grounding_checked", event.data)
            verdicts.append(verdict)
        return verdicts

    def _rate_claims(
        self, state: RunState, claims: dict[int, Claim], session: dict[str, Event]
    ) -> dict[int, ChoiceAnswer]:
        """Ask the decider to pick an option for each claim.

        All claims go in one request. The decider reads this run's results and
        any older result a claim cites. A failure is logged with a warning.

        Args:
            state: The current run.
            claims: The claims that passed the code checks, by their place.
            session: Every tool result in the session, by evidence ID.

        Returns:
            Each claim's answer, by its place. Empty if there is no decider or
            it failed.
        """
        if self._decider is None or not claims:
            return {}
        shown = {s for claim in claims.values() for s in claim.sources}
        shown |= {
            str(e.data["evidence_id"])
            for e in state.list_events(TOOL_RESULT)
            if "evidence_id" in e.data
        }
        calls = self._read_calls(state)
        request = DeciderRequest(
            state="\n\n".join(
                self._show_result(evidence_id, event, calls)
                for evidence_id, event in session.items()
                if evidence_id in shown
            ),
            questions={
                f"claim_{index}": self._build_question(claim)
                for index, claim in claims.items()
            },
        )
        try:
            response = self._decider.ask_questions(request)
            return {
                index: response.read_answer(f"claim_{index}", ChoiceAnswer)
                for index in claims
            }
        except DeciderError as error:
            event = state.append_event(
                "on_model_stop", "grounding_check_failed", error=str(error)
            )
            trace.get_current_span().add_event("grounding_check_failed", event.data)
            logger.warning("grounding check failed: %s", error)
            return {}

    def _build_question(self, claim: Claim) -> ChoiceQuestion:
        """Write the decider's question for one claim.

        Args:
            claim: The claim.

        Returns:
            The question, with the options as its criteria.
        """
        instructions = self._prompts.get_prompt(
            "grounding", claim=claim.text, sources=", ".join(claim.sources)
        )
        return ChoiceQuestion(instructions=instructions, criteria=self._options)

    def _show_result(
        self, evidence_id: str, event: Event, calls: dict[str, ToolCall]
    ) -> str:
        """Write one tool result for the decider, with the call that made it.

        Args:
            evidence_id: The result's evidence ID.
            event: The recorded result.
            calls: Every tool call in the session, by call ID.

        Returns:
            The result, cut to the first grounding_result_max_chars.
        """
        call = calls.get(str(event.data.get("call_id")))
        made_by = (
            f"{call.name} {json.dumps(call.arguments, ensure_ascii=False)}"
            if call
            else event.key
        )
        output = self._read_output(event.text)[: self._result_max_chars]
        return f"[Result {evidence_id}]\nCall: {made_by}\nOutput: {output}"

    @staticmethod
    def _read_calls(state: RunState) -> dict[str, ToolCall]:
        """Return every tool call in the session.

        Args:
            state: The current run.

        Returns:
            Each call, by its ID.
        """
        return {
            call.id: call
            for e in state.event_store.list_events(AGENT_MESSAGE)
            if e.payload
            for call in Message.model_validate(e.payload).tool_calls
        }

    @staticmethod
    def _read_list(text: str) -> dict[str, str]:
        """Read a prompt made of "name: text" lines.

        Args:
            text: The prompt.

        Returns:
            Each line's text, by its name, in file order.
        """
        pairs = (line.split(": ", 1) for line in text.splitlines() if line.strip())
        return {name: value for name, value in pairs}

    @staticmethod
    def _read_output(text: str) -> str:
        """Return a recorded tool result without its tags.

        Args:
            text: The tool result as the model read it.

        Returns:
            The text inside <tool_result>.
        """
        if text.startswith("<tool_result"):
            text = text.split("\n", 1)[-1]
        return text.split("\n</tool_result>", 1)[0]

    @staticmethod
    def _check_claim(claim: Claim, session_ids: set[str]) -> tuple[str, int]:
        """Run the code steps on one claim.

        Args:
            claim: The claim.
            session_ids: Evidence IDs of every tool result in the session.

        Returns:
            The verdict, and the step that decided it.
        """
        if not claim.fact_included:
            return "no_grounding_needed", 1
        if not claim.sources:
            return "no_source", 1
        if not set(claim.sources) <= session_ids:
            return "bad_source", 2
        return "code_passed", 2

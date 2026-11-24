"""Guardrails that check the model's answer."""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING

from opentelemetry import trace

from ..answer import Claim, parse_answer
from ..decider import (
    Decider,
    DeciderError,
    DeciderRequest,
    ScoreAnswer,
    ScoreQuestion,
)
from ..event_store import TOOL_RESULT, RunState
from ..middleware import CONTINUE, Decision, Inject, Middleware, Pause, Stop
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

    With enforcement on, failed claims go back to the model. After the last
    round they are left out. See docs/tool_grounding.md.
    """

    # Set by tool_registry.py and agent.py, so not tunable.
    FAILED_PREFIXES = ("Error:", "Refused:")
    # The decider's levels, lowest first.
    LEVELS = ["contradicted", "not supported", "supported"]
    # Set by _check_claim and _pick_verdict. Every other verdict fails.
    PASSED = frozenset({"no_grounding_needed", "code_passed", "supported"})

    def __init__(
        self, settings: Settings, prompts: PromptRegistry, decider: Decider | None
    ) -> None:
        """Set up the gate.

        Args:
            settings: Application settings.
            prompts: Where the grounding prompts are read from.
            decider: Rates the claims that pass the code checks. None skips it.
        """
        self._prompts = prompts
        self._decider = decider
        self._pass_threshold = settings.grounding_pass_threshold
        self._result_max_chars = settings.grounding_result_max_chars
        self._enforce = settings.grounding_enforce
        self._max_rounds = settings.grounding_max_rounds

    def on_model_stop(self, state: RunState, answer: str) -> Decision:
        """Check every claim, then pass the answer, send it back or trim it.

        Args:
            state: The current run.
            answer: The model's final message.

        Returns:
            CONTINUE if enforcement is off or every claim passed. Inject with
            the failed claims while rounds and steps are left. Otherwise Stop,
            with only the passed claims and a note.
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
                f'- "{claim.text}": {verdict}' for claim, verdict in failed
            )
            return Inject(self._prompts.get_prompt("grounding_feedback", claims=lines))

        kept = [claim.text for claim, verdict in checked if verdict in self.PASSED]
        return Stop("\n".join([*kept, self._prompts.get_prompt("grounding_removed")]))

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
        results = {
            str(e.data["evidence_id"]): self._read_output(e.text)
            for e in state.event_store.list_events(TOOL_RESULT)
            if "evidence_id" in e.data
        }
        done_ids = {
            str(e.data["evidence_id"])
            for e in state.list_events(TOOL_RESULT)
            if "evidence_id" in e.data
            and not self._read_output(e.text).startswith(self.FAILED_PREFIXES)
        }
        session_ids = set(results)
        checks = [self._check_claim(claim, session_ids, done_ids) for claim in claims]
        passed = {
            index: claims[index]
            for index, (verdict, _) in enumerate(checks)
            if verdict == "code_passed"
        }
        ratings = self._rate_claims(state, passed, results)
        verdicts = []
        for index, claim in enumerate(claims):
            verdict, step = checks[index]
            rating = ratings.get(index)
            if rating is not None:
                verdict, step = self._pick_verdict(rating), 4
            event = state.append_event(
                "on_model_stop",
                "grounding_checked",
                key=verdict,
                verdict=verdict,
                step=step,
                score=None if rating is None else rating.score,
                round=round_number,
                claim_type=claim.type,
                claim=claim.text,
                sources=claim.sources,
            )
            span.add_event("grounding_checked", event.data)
            verdicts.append(verdict)
        return verdicts

    def _rate_claims(
        self, state: RunState, claims: dict[int, Claim], results: dict[str, str]
    ) -> dict[int, ScoreAnswer]:
        """Ask the decider to rate claims against their cited results.

        All claims go in one request. A failure is logged with a warning.

        Args:
            state: The current run.
            claims: The claims that passed the code checks, by their place.
            results: Every tool result in the session, by evidence ID.

        Returns:
            Each claim's rating, by its place. Empty if there is no decider or
            it failed.
        """
        if self._decider is None or not claims:
            return {}
        cited = dict.fromkeys(s for claim in claims.values() for s in claim.sources)
        request = DeciderRequest(
            state="\n\n".join(
                f"[Result {s}]\n{results[s][: self._result_max_chars]}" for s in cited
            ),
            questions={
                f"claim_{index}": self._build_question(claim)
                for index, claim in claims.items()
            },
        )
        try:
            response = self._decider.ask_questions(request)
            return {
                index: response.read_answer(f"claim_{index}", ScoreAnswer)
                for index in claims
            }
        except DeciderError as error:
            event = state.append_event(
                "on_model_stop", "grounding_check_failed", error=str(error)
            )
            trace.get_current_span().add_event("grounding_check_failed", event.data)
            logger.warning("grounding check failed: %s", error)
            return {}

    def _build_question(self, claim: Claim) -> ScoreQuestion:
        """Write the decider's question for one claim.

        Args:
            claim: The claim.

        Returns:
            The question, rated against LEVELS.
        """
        instructions = self._prompts.get_prompt(
            "grounding",
            claim_type=claim.type,
            claim=claim.text,
            sources=", ".join(claim.sources),
        )
        return ScoreQuestion(instructions=instructions, criteria=self.LEVELS)

    def _pick_verdict(self, rating: ScoreAnswer) -> str:
        """Turn the decider's rating into a verdict.

        Args:
            rating: The decider's rating of one claim.

        Returns:
            supported at or above the pass threshold. Below it, the nearer of
            contradicted and not_supported.
        """
        if rating.fraction >= self._pass_threshold:
            return "supported"
        return "contradicted" if round(rating.score) == 0 else "not_supported"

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
    def _check_claim(
        claim: Claim, session_ids: set[str], done_ids: set[str]
    ) -> tuple[str, int]:
        """Run the code steps on one claim.

        Args:
            claim: The claim.
            session_ids: Evidence IDs of every tool result in the session.
            done_ids: Evidence IDs of this run's results that did not fail.

        Returns:
            The verdict, and the step that decided it.
        """
        if claim.type in ("chat", "opinion"):
            return "no_grounding_needed", 1
        if not claim.sources:
            return "no_source", 1
        if not set(claim.sources) <= session_ids:
            return "bad_source", 2
        if claim.type == "fact":
            return "code_passed", 2
        if not set(claim.sources) & done_ids:
            return "action_not_done", 3
        return "code_passed", 3

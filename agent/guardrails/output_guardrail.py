"""Guardrails that check the model's answer."""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING

from opentelemetry import trace

from ..answer import Claim, parse_answer
from ..event_store import TOOL_RESULT, RunState
from ..middleware import CONTINUE, Decision, Inject, Middleware, Pause, Stop
from ..subagents import Mode, SubAgentRegistry, SubTask

if TYPE_CHECKING:
    from src.config import Settings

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
    """Check each claim's sources with code, and log a verdict.

    Log only: it never blocks an answer. See docs/tool_grounding.md.
    """

    # Set by tool_registry.py and agent.py, so not tunable.
    FAILED_PREFIXES = ("Error:", "Refused:")

    def on_model_stop(self, state: RunState, answer: str) -> Decision:
        """Check every claim in the answer, then let it through.

        Args:
            state: The current run.
            answer: The model's final message.

        Returns:
            Always CONTINUE.
        """
        span = trace.get_current_span()
        parsed = parse_answer(answer)
        if parsed is None:
            state.append_event("on_model_stop", "grounding_skipped")
            span.add_event("grounding_skipped")
            return CONTINUE

        session_ids = {
            str(e.data["evidence_id"])
            for e in state.event_store.list_events(TOOL_RESULT)
            if "evidence_id" in e.data
        }
        done_ids = {
            str(e.data["evidence_id"])
            for e in state.list_events(TOOL_RESULT)
            if "evidence_id" in e.data
            and not self._read_output(e.text).startswith(self.FAILED_PREFIXES)
        }
        for claim in parsed.claims:
            verdict, step = self._check_claim(claim, session_ids, done_ids)
            event = state.append_event(
                "on_model_stop",
                "grounding_checked",
                key=verdict,
                verdict=verdict,
                step=step,
                claim_type=claim.type,
                claim=claim.text,
                sources=claim.sources,
            )
            span.add_event("grounding_checked", event.data)
        return CONTINUE

    @staticmethod
    def _read_output(text: str) -> str:
        """Return a recorded tool result without its opening tag.

        Args:
            text: The tool result as the model read it.

        Returns:
            The text inside <tool_result>.
        """
        if text.startswith("<tool_result"):
            return text.split("\n", 1)[-1]
        return text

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

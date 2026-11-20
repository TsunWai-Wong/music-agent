"""The middleware that tells a scheduled run its rule, and decides if it is sent."""

import logging
from typing import Literal

from agent.event_store import EventStore, RunState
from agent.middleware import CONTINUE, Decision, Inject, Middleware
from agent.prompts import PromptRegistry

from .models import RunFailed, SentMessage, format_messages
from .novelty import NoveltyRater

logger = logging.getLogger(__name__)

Notify = Literal["always", "when_new"]

# The event the gate writes when the run ends.
_DECIDED = "notify_decided"


class NotifyGate(Middleware):
    """Gives the agent the task's rule and earlier messages, then judges it.

    With "always", every answer is sent. With "when_new", the answer is sent
    only if its novelty score reaches the threshold. The decision goes on the
    run's log, where read_send_decision finds it.
    """

    def __init__(
        self,
        notify: Notify,
        recent: list[SentMessage],
        rater: NoveltyRater,
        threshold: float,
        prompts: PromptRegistry,
        message_max_chars: int,
    ) -> None:
        """Set up the gate for one run.

        Args:
            notify: When the task sends: "always" or "when_new".
            recent: Messages already sent for the task, newest first.
            rater: Gives the answer a novelty score.
            threshold: The lowest novelty score that is sent.
            prompts: Where the run's rule is read from.
            message_max_chars: The most of each earlier message the agent reads.
        """
        self._notify = notify
        self._recent = recent
        self._rater = rater
        self._threshold = threshold
        self._rule = prompts.get_prompt(
            f"scheduled_{notify}",
            recent=format_messages(recent, message_max_chars),
        )

    def on_run_start(self, state: RunState, question: str) -> Decision:
        """Tell the agent the task's rule and earlier messages.

        Args:
            state: The current run.
            question: The task prompt.

        Returns:
            The rule to add before the prompt. Sub-agents get nothing.
        """
        if state.depth > 0:
            return CONTINUE
        return Inject(self._rule)

    def on_run_end(self, state: RunState, answer: str) -> Decision:
        """Decide if the answer is sent, and put the decision on the log.

        Args:
            state: The current run.
            answer: The final answer.

        Returns:
            CONTINUE. The decision is on the log instead.

        Raises:
            RunFailed: The rater gave no score.
            DeciderError: The decider failed.
        """
        if state.depth > 0:
            return CONTINUE
        novelty = None
        send = True
        if self._notify == "when_new":
            novelty = self._rater.rate_novelty(answer, self._recent)
            send = novelty >= self._threshold
            logger.info("Novelty %.2f, threshold %.2f", novelty, self._threshold)
        state.append_event("on_run_end", _DECIDED, send=send, novelty=novelty)
        return CONTINUE


def read_send_decision(events: EventStore) -> bool:
    """Read whether the gate decided to send the run's answer.

    Args:
        events: The run's session log.

    Returns:
        True if the answer is sent.

    Raises:
        RunFailed: The log has no decision, so no gate ran.
    """
    event = events.get_last_event(_DECIDED)
    if event is None:
        raise RunFailed("the run has no notify decision")
    return bool(event.data["send"])

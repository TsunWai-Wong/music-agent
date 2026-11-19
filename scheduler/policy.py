"""Whether anyone hears about a run."""

from datetime import datetime, timedelta
from typing import Literal, Protocol

from pydantic import BaseModel

from .outcome import Outcome, StateRecord


class Decision(BaseModel):
    """A message to send."""

    kind: Literal["digest", "new", "reminder", "recovery"]
    subject: str
    body: str


class Policy(Protocol):
    """Decides which runs are worth a message."""

    def decide_delivery(
        self, outcome: Outcome, prior: StateRecord | None, now: datetime
    ) -> Decision | None:
        """Decide the message this outcome needs.

        Args:
            outcome: This run's verdict.
            prior: What an earlier run said, if anything.
            now: The current time.

        Returns:
            The message to send, or None to stay silent.
        """


class DeliverAlways(BaseModel):
    """Digest: every run is sent."""

    def decide_delivery(
        self, outcome: Outcome, prior: StateRecord | None, now: datetime
    ) -> Decision | None:
        """Send every run.

        Args:
            outcome: This run's verdict.
            prior: What an earlier run said. Ignored.
            now: The current time. Ignored.

        Returns:
            The message to send.
        """
        kind = "new" if outcome.status == "error" else "digest"
        return Decision(
            kind=kind, subject=outcome.title or "Digest", body=outcome.body
        )


class DeliverOnTransition(BaseModel):
    """Monitor: send when the status changes, not on every run."""

    # None never repeats an alert.
    renotify_after: timedelta | None
    notify_recovery: bool

    def decide_delivery(
        self, outcome: Outcome, prior: StateRecord | None, now: datetime
    ) -> Decision | None:
        """Send new problems, recoveries and due reminders.

        Args:
            outcome: This run's verdict.
            prior: For an ok run, the task's last problem. Otherwise the
                state of the same fingerprint.
            now: The current time.

        Returns:
            The message to send, or None to stay silent.
        """
        if outcome.status == "ok":
            if prior and prior.status != "ok" and self.notify_recovery:
                return Decision(
                    kind="recovery",
                    subject=f"Recovered: {prior.title}",
                    body=outcome.body,
                )
            return None

        # "error" is handled like "alert": a monitor that cannot run is news.
        if prior is None or prior.status == "ok":
            return Decision(kind="new", subject=outcome.title, body=outcome.body)

        if (
            self.renotify_after is not None
            and prior.last_delivered is not None
            and now - prior.last_delivered >= self.renotify_after
        ):
            return Decision(
                kind="reminder",
                subject=f"Still: {outcome.title}",
                body=outcome.body,
            )

        return None

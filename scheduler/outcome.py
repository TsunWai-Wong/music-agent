"""The typed verdict of one scheduled run, and the tool that records it."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

Status = Literal["ok", "alert", "error"]


class Outcome(BaseModel):
    """One run's verdict."""

    model_config = ConfigDict(frozen=True)

    status: Status
    title: str = ""
    body: str = ""
    # Names what is wrong, and stays the same while it stays wrong.
    fingerprint: str = ""


class StateRecord(BaseModel):
    """What an earlier run said about one fingerprint."""

    model_config = ConfigDict(frozen=True)

    status: Status
    title: str = ""
    last_seen: datetime
    # None when nothing about it was ever sent.
    last_delivered: datetime | None = None


class OutcomeSink:
    """Collects the verdict of one run. Never share it between runs."""

    def __init__(self) -> None:
        """Start with no verdict."""
        self.outcome: Outcome | None = None

    def report_outcome(
        self, status: str, title: str, body: str, fingerprint: str = ""
    ) -> str:
        """Report the result of this check. Call exactly once, at the end.

        Args:
            status: "ok" if everything you checked is within its threshold,
                "alert" if any of it is breached.
            title: One line naming what you found; used as the alert subject.
            body: The detail behind the verdict, including the numbers you read.
            fingerprint: Stable identifier for WHAT is wrong, such as
                "disk:/var". Use the same string on every run that finds the
                same problem, and leave it empty when the status is ok.

        Returns:
            A note for the model that the report was taken, or an error.
        """
        # "error" is only for the runner: it means the run did not finish.
        if status not in ("ok", "alert"):
            return "Error: status must be 'ok' or 'alert'."

        self.outcome = Outcome(
            status=status, title=title, body=body, fingerprint=fingerprint
        )
        return "Reported. You are done — reply 'done' without calling more tools."

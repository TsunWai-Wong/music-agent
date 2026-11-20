"""Data shared by the runner, the store, the monitor and the notify gate."""

from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field


class Message(BaseModel):
    """A message for the user."""

    model_config = ConfigDict(frozen=True)

    subject: str
    body: str


class SentMessage(Message):
    """A message the user already got."""

    sent_at: datetime


class RunResult(BaseModel):
    """What one run sends, and the state to save once it is sent.

    Nothing is saved if sending fails, so the next run finds it again.
    """

    model_config = ConfigDict(frozen=True)

    message: Message | None = None
    # Normalized URLs of the items monitor_tool returned.
    seen_keys: list[str] = Field(default_factory=list)
    # The newest text of each page monitor_webpage read, by normalized URL.
    snapshots: dict[str, str] = Field(default_factory=dict)


class RunFailed(Exception):
    """A run could not finish, such as when the agent gave no answer."""


def format_messages(messages: list[SentMessage], max_chars: int) -> str:
    """Write earlier messages as text for a model.

    Args:
        messages: The messages, newest first.
        max_chars: The most of each body to keep.

    Returns:
        The messages, or "(none yet)".
    """
    if not messages:
        return "(none yet)"
    return "\n\n".join(
        f"[{message.sent_at.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC] "
        f"{message.subject}\n{message.body[:max_chars]}"
        for message in messages
    )

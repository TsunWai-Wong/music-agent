"""A session: one conversation, its user, and its event log."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

from .event_store import EventStore, RunState
from .models import JsonObject

ACTIVE = "active"
CLOSED = "closed"


class SessionClosed(Exception):
    """A run was started on a session that has ended."""


@dataclass
class Session:
    """One conversation.

    `user_id` None means nobody owns it, so no memory is written for anyone.
    """

    id: str
    user_id: str | None = None
    event_store: EventStore = field(default_factory=EventStore)
    created_at: float = field(default_factory=time.time)
    status: str = ACTIVE

    @classmethod
    def begin_session(cls, user_id: str | None = None) -> Session:
        """Start a new session for a user."""
        return cls(id=uuid.uuid4().hex, user_id=user_id)

    def begin_run(self, task: str) -> RunState:
        """Start a run in this session.

        Args:
            task: What the run is for.

        Returns:
            The new run.

        Raises:
            SessionClosed: The session has ended.
        """
        if self.status == CLOSED:
            raise SessionClosed(f"session {self.id} is closed")
        return RunState.begin_run(task, event_store=self.event_store)

    def close_session(self) -> None:
        """End the session. Safe to call twice."""
        self.status = CLOSED

    @property
    def updated_at(self) -> float:
        """When the session last had activity."""
        events = list(self.event_store)
        return events[-1].at if events else self.created_at

    def compute_usage(self) -> dict[str, int]:
        """Total this conversation's tokens, across every run and sub-agent.

        Skips subagent_returned: sub-agent calls are already on this log.

        Returns:
            Input, output and total token counts.
        """
        return {
            "input_tokens": self.event_store.sum_field("model_call", "input_tokens"),
            "output_tokens": self.event_store.sum_field("model_call", "output_tokens"),
            "total_tokens": self.event_store.sum_field("model_call", "tokens"),
        }

    def to_dict(self) -> JsonObject:
        """Serialize this session and its log."""
        return {
            "id": self.id,
            "user_id": self.user_id,
            "created_at": self.created_at,
            "status": self.status,
            "event_store": self.event_store.to_dict(),
        }

    @classmethod
    def from_dict(cls, raw: JsonObject) -> Session:
        """Rebuild a session from to_dict() output."""
        data = dict(raw)
        return cls(
            event_store=EventStore.from_dict(data.pop("event_store")), **data
        )

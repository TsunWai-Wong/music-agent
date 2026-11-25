"""The append-only session log, and RunState, its view of one run."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING

from .models import JsonObject

if TYPE_CHECKING:
    from .providers import Message

USER_MESSAGE = "user_message"
AGENT_MESSAGE = "agent_message"
# A middleware's message to the model, sent as a user turn.
INJECTED_MESSAGE = "injected_message"
TOOL_RESULT = "tool_result"
HISTORY_SUMMARIZED = "history_summarized"

# Explicit, so bookkeeping kinds cannot reach the model.
HISTORY_KINDS = frozenset(
    {USER_MESSAGE, AGENT_MESSAGE, INJECTED_MESSAGE, TOOL_RESULT, HISTORY_SUMMARIZED}
)

# Not INJECTED_MESSAGE: the user never wrote it.
MEMORY_KINDS = frozenset({USER_MESSAGE, AGENT_MESSAGE})


@dataclass(frozen=True)
class Event:
    """One line in the log.

    Attributes:
        seq: Position in the log.
        run_id: The run that wrote it.
        seam: Where in the loop it was written.
        kind: What happened.
        key: What it was about, so an approval binds to one subject.
        data: Extra fields.
        text: The readable message text.
        payload: The full message. Must stay JSON-safe so a run can resume.
        depth: Sub-agent depth, used to keep sub-agent turns out of history.
        at: When it was written.
    """

    seq: int
    run_id: str
    seam: str
    kind: str
    key: str = ""
    data: JsonObject = field(default_factory=dict)
    text: str = ""
    payload: JsonObject | None = None
    depth: int = 0
    at: float = field(default_factory=time.time)

    def to_dict(self) -> JsonObject:
        """Serialize this event."""
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: JsonObject) -> Event:
        """Rebuild an event from to_dict() output."""
        return cls(**raw)


class EventStore:
    """Append-only log of a session. No update and no delete.

    Readers take an optional run_id. None means the whole session.
    Writes are locked, so threads get unique seqs and evidence IDs.
    Reads are not locked.
    """

    def __init__(self, events: list[Event] | None = None) -> None:
        """Start from existing events, or empty.

        Args:
            events: Events to load.
        """
        self._events: list[Event] = list(events or [])
        self._lock = threading.Lock()
        # Start after the highest ID, so a reloaded log never reuses one.
        self._evidence_count = max(
            (
                int(e.data["evidence_id"][1:])
                for e in self._events
                if "evidence_id" in e.data
            ),
            default=0,
        )

    def claim_evidence_id(self) -> str:
        """Return the next evidence ID in this session, such as E3.

        Returns:
            The new ID.
        """
        with self._lock:
            self._evidence_count += 1
            return f"E{self._evidence_count}"

    def append_event(
        self,
        run_id: str,
        seam: str,
        kind: str,
        key: str = "",
        *,
        text: str = "",
        payload: JsonObject | None = None,
        depth: int = 0,
        **data: object,
    ) -> Event:
        """Add one event to the log.

        Args:
            run_id: The run writing it.
            seam: Where in the loop it was written.
            kind: What happened.
            key: What it was about.
            text: The readable message text.
            payload: The full message.
            depth: Sub-agent depth.
            **data: Extra fields.

        Returns:
            The new event.
        """
        with self._lock:
            event = Event(
                seq=len(self._events),
                run_id=run_id,
                seam=seam,
                kind=kind,
                key=key,
                data=data,
                text=text,
                payload=payload,
                depth=depth,
            )
            self._events.append(event)
        return event

    def list_events(
        self,
        kind: str | None = None,
        key: str | None = None,
        run_id: str | None = None,
        since: int = -1,
    ) -> list[Event]:
        """Return events matching the filters, after seq `since`."""
        return [
            e
            for e in self._events
            if e.seq > since
            and (kind is None or e.kind == kind)
            and (key is None or e.key == key)
            and (run_id is None or e.run_id == run_id)
        ]

    def count_events(
        self, kind: str, key: str | None = None, run_id: str | None = None
    ) -> int:
        """Count matching events."""
        return len(self.list_events(kind, key, run_id))

    def has_event(
        self, kind: str, key: str | None = None, run_id: str | None = None
    ) -> bool:
        """Say whether any event matches."""
        return bool(self.list_events(kind, key, run_id))

    def get_last_event(
        self, kind: str, key: str | None = None, run_id: str | None = None
    ) -> Event | None:
        """Return the newest matching event, if any."""
        found = self.list_events(kind, key, run_id)
        return found[-1] if found else None

    def sum_field(self, kind: str, field_name: str, run_id: str | None = None) -> int:
        """Total one numeric field across matching events."""
        return sum(
            int(e.data.get(field_name, 0)) for e in self.list_events(kind, None, run_id)
        )

    def list_history(self, run_id: str | None = None) -> list[Event]:
        """Return the events a request's messages are built from.

        The last summary leads, and the turns it covers are dropped.

        Args:
            run_id: Read only this run. None reads the depth-0 session turns.

        Returns:
            The history events, oldest first.
        """
        summary = self.get_last_event(HISTORY_SUMMARIZED, run_id=run_id)
        since = summary.seq - 1 if summary else -1
        return [
            e
            for e in self.list_events(run_id=run_id, since=since)
            if e.kind in HISTORY_KINDS and (run_id is not None or e.depth == 0)
        ]

    def list_unrecorded(self) -> list[Event]:
        """Return conversation events the memory writer has not seen."""
        flushed = self.get_last_event("memory_flushed")
        since = int(flushed.data.get("through_seq", -1)) if flushed else -1
        return [
            e
            for e in self.list_events(since=since)
            if e.depth == 0 and e.kind in MEMORY_KINDS
        ]

    def __iter__(self) -> Iterator[Event]:
        """Iterate over events, oldest first."""
        return iter(self._events)

    def __len__(self) -> int:
        """Return the number of events."""
        return len(self._events)

    def to_dict(self) -> JsonObject:
        """Serialize the log."""
        return {"events": [e.to_dict() for e in self._events]}

    @classmethod
    def from_dict(cls, raw: JsonObject) -> EventStore:
        """Rebuild a log from to_dict() output."""
        return cls([Event.from_dict(e) for e in raw["events"]])


@dataclass
class RunState:
    """One run's identity and its view of the session's log.

    Every reader binds run_id, so per-run counts ignore other runs.
    """

    run_id: str
    task: str
    depth: int = 0
    parent_run_id: str | None = None
    workspace_ref: str = ""
    event_store: EventStore = field(default_factory=EventStore)

    @classmethod
    def begin_run(
        cls,
        task: str,
        event_store: EventStore | None = None,
        depth: int = 0,
        parent_run_id: str | None = None,
    ) -> RunState:
        """Start a run and stamp it on the log.

        Args:
            task: What the run is for.
            event_store: The session's log. None makes a private one.
            depth: Sub-agent depth.
            parent_run_id: The run that spawned this one.

        Returns:
            The new run.
        """
        state = cls(
            run_id=uuid.uuid4().hex[:12],
            task=task,
            depth=depth,
            parent_run_id=parent_run_id,
            event_store=event_store if event_store is not None else EventStore(),
        )
        state.append_event("run", "run_started", key=state.run_id, task=task)
        return state

    def create_child(self, task: str) -> RunState:
        """Start a sub-agent's run, one level deeper, on the same log."""
        return RunState.begin_run(
            task,
            event_store=self.event_store,
            depth=self.depth + 1,
            parent_run_id=self.run_id,
        )

    def append_event(
        self,
        seam: str,
        kind: str,
        key: str = "",
        *,
        text: str = "",
        payload: JsonObject | None = None,
        **data: object,
    ) -> Event:
        """Add an event for this run.

        **data must not use an Event field name: run_id, seam, kind, key, text,
        payload, depth, seq or at.
        """
        return self.event_store.append_event(
            self.run_id,
            seam,
            kind,
            key,
            text=text,
            payload=payload,
            depth=self.depth,
            **data,
        )

    def count_events(self, kind: str, key: str | None = None) -> int:
        """Count this run's matching events."""
        return self.event_store.count_events(kind, key, self.run_id)

    def has_event(self, kind: str, key: str | None = None) -> bool:
        """Say whether this run has a matching event."""
        return self.event_store.has_event(kind, key, self.run_id)

    def get_last_event(self, kind: str, key: str | None = None) -> Event | None:
        """Return this run's newest matching event, if any."""
        return self.event_store.get_last_event(kind, key, self.run_id)

    def list_events(
        self, kind: str | None = None, key: str | None = None
    ) -> list[Event]:
        """Return this run's matching events."""
        return self.event_store.list_events(kind, key, self.run_id)

    def list_history(self) -> list[Event]:
        """Return the history this run's model calls are built from.

        Returns:
            The session's history at depth 0, else this run's own history.
        """
        return self.event_store.list_history(None if self.depth == 0 else self.run_id)

    def list_session_history(self) -> list[Event]:
        """Return the whole session's history, not just this run's.

        Context belongs to the conversation, so its budget must not reset per run.
        """
        return self.event_store.list_history()

    def record_message(
        self, kind: str, message: Message, key: str = "", **data: object
    ) -> Event:
        """Record a history turn, filling both text and payload from the message.

        Args:
            kind: What happened.
            message: The turn.
            key: What it was about.
            **data: Extra fields.

        Returns:
            The new event.
        """
        return self.append_event(
            "history",
            kind,
            key,
            text=message.text or "",
            payload=message.model_dump(),
            **data,
        )

    @property
    def artifact_hash(self) -> str:
        """The hash of the current artifact, if any."""
        event = self.get_last_event("artifact_hashed")
        return event.key if event else ""

    def count_steps(self) -> int:
        """Count this run's steps. Each step makes one model call.

        Returns:
            The number of steps.
        """
        return self.count_events("model_call")

    @property
    def total_tokens(self) -> int:
        """This run's token spend, sub-agents included."""
        return self.event_store.sum_field(
            "model_call", "tokens", self.run_id
        ) + self.event_store.sum_field("subagent_returned", "tokens", self.run_id)

    def stamp_artifact(self, digest: str) -> Event:
        """Record an artifact hash. A new hash voids approvals of the old one."""
        return self.append_event("artifact", "artifact_hashed", key=digest)

    def to_dict(self) -> JsonObject:
        """Serialize this run, without the session's log."""
        return {
            "run_id": self.run_id,
            "task": self.task,
            "depth": self.depth,
            "parent_run_id": self.parent_run_id,
            "workspace_ref": self.workspace_ref,
        }

    @classmethod
    def from_dict(cls, raw: JsonObject, event_store: EventStore) -> RunState:
        """Rebuild a run from to_dict() output and its session's log."""
        return cls(event_store=event_store, **raw)

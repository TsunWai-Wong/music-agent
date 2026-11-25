"""Tests for the event log."""

from __future__ import annotations

import sys
import threading

from agent.event_store import TOOL_RESULT, EventStore, RunState


def test_parallel_writers_get_unique_seqs() -> None:
    """Writers started together still get seqs 0..n-1 in log order."""
    store = EventStore()
    threads, writes = 50, 20
    barrier = threading.Barrier(threads)

    def write_events() -> None:
        """Wait for every writer, then append events."""
        barrier.wait()
        for _ in range(writes):
            store.append_event("run", "test", "tick")

    interval = sys.getswitchinterval()
    # Switch threads often, so a race shows up under the GIL.
    sys.setswitchinterval(1e-6)
    try:
        workers = [threading.Thread(target=write_events) for _ in range(threads)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
    finally:
        sys.setswitchinterval(interval)

    assert [e.seq for e in store] == list(range(threads * writes))


def test_round_trip_keeps_events() -> None:
    """to_dict() holds only events, and the rebuilt log can still append."""
    store = EventStore()
    store.append_event("run", "test", "tick", text="hi")

    raw = store.to_dict()
    rebuilt = EventStore.from_dict(raw)
    rebuilt.append_event("run", "test", "tick")

    assert list(raw) == ["events"]
    assert [e.seq for e in rebuilt] == [0, 1]
    assert list(rebuilt)[0] == list(store)[0]


def test_evidence_ids_span_sub_agents_and_reloads() -> None:
    """A sub-agent shares the count, and a reloaded log continues it."""
    parent = RunState.begin_run("q")
    child = parent.create_child("brief")
    first = parent.event_store.claim_evidence_id()
    second = child.event_store.claim_evidence_id()
    child.append_event("history", TOOL_RESULT, evidence_id=second)

    rebuilt = EventStore.from_dict(parent.event_store.to_dict())

    assert [first, second, rebuilt.claim_evidence_id()] == ["E1", "E2", "E3"]

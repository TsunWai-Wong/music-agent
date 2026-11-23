"""Tests for which runs keep their tool results in the prompt."""

from __future__ import annotations

import pytest

from agent.context_assembler import ContextAssembler
from agent.event_store import (
    AGENT_MESSAGE,
    TOOL_RESULT,
    USER_MESSAGE,
    EventStore,
    RunState,
)
from agent.providers import Message, ToolCall, ToolResult
from src.config import Settings


@pytest.fixture(scope="module")
def settings() -> Settings:
    """Load the settings once for every test here.

    Returns:
        The settings from .env and config.toml.
    """
    return Settings()


def _record_tool_call(state: RunState, call_id: str) -> None:
    """Record one tool call and its result, both named by call_id.

    Args:
        state: The run that makes the call.
        call_id: The call's id, also used as the tool's output.
    """
    call = ToolCall(id=call_id, name="search_music")
    result = ToolResult(call_id=call_id, name=call.name, output=call_id)
    state.record_message(
        AGENT_MESSAGE, Message(role="assistant", tool_calls=[call])
    )
    state.record_message(
        TOOL_RESULT,
        Message(role="tool", text=call_id, tool_result=result),
        key=call.name,
    )


def _record_run(store: EventStore, name: str, injected: int = 0) -> RunState:
    """Record a run that calls a tool before and after each injected message.

    Args:
        store: The session's log.
        name: The run's question. Its call ids start with it.
        injected: How many messages a gate injects.

    Returns:
        The run.
    """
    state = RunState.begin_run(name, event_store=store)
    state.record_message(USER_MESSAGE, Message(role="user", text=name))
    for i in range(injected + 1):
        if i:
            state.record_message(
                USER_MESSAGE, Message(role="user", text="Check it again.")
            )
        _record_tool_call(state, f"{name}-{i}")
    state.record_message(AGENT_MESSAGE, Message(role="assistant", text="Done."))
    return state


def _list_kept_calls(
    settings: Settings, keep_last_runs: int, state: RunState
) -> tuple[list[str], list[str]]:
    """Build the messages and list the tool calls and results they keep.

    Args:
        settings: The settings to change.
        keep_last_runs: The runs that keep their tool results.
        state: The current run.

    Returns:
        The kept call ids, and the kept result outputs.
    """
    kept = settings.model_copy(update={"context_keep_last_runs": keep_last_runs})
    messages = ContextAssembler(kept, "").build_messages(state)
    calls = [call.id for m in messages for call in m.tool_calls]
    results = [m.text for m in messages if m.role == "tool"]
    return calls, results


def test_injected_messages_keep_their_run(settings: Settings) -> None:
    """A run with 3 injected messages keeps all its tool results."""
    state = _record_run(EventStore(), "run", injected=3)

    calls, results = _list_kept_calls(settings, 1, state)

    expected = ["run-0", "run-1", "run-2", "run-3"]
    assert calls == expected
    assert results == expected


def test_only_older_runs_lose_tool_results(settings: Settings) -> None:
    """With 5 runs and 3 kept, only the 2 oldest lose their tool results."""
    store = EventStore()
    for i in range(5):
        state = _record_run(store, f"run{i}")

    calls, results = _list_kept_calls(settings, 3, state)

    expected = ["run2-0", "run3-0", "run4-0"]
    assert calls == expected
    assert results == expected

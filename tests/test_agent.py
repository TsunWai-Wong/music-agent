"""Tests for the evidence IDs the agent loop gives tool results."""

from __future__ import annotations

from typing import cast

from agent.agent import Agent
from agent.event_store import TOOL_RESULT, RunState
from agent.guardrails import ToolResultSanitizer
from agent.llm_service import LLMService
from agent.middleware import MiddlewareRegistry
from agent.providers import ChatResponse, Message, ToolCall
from agent.tool_registry import ToolRegistry, ToolSchema
from src.config import Settings


class _ScriptedLLM:
    """Reply with fixed responses, one per call."""

    build_user_message = staticmethod(LLMService.build_user_message)

    def __init__(self, responses: list[ChatResponse]) -> None:
        """Set the replies.

        Args:
            responses: The replies, in order.
        """
        self.responses = iter(responses)

    def send_chat(
        self,
        messages: list[Message],
        system: str | None = None,
        tools: list[ToolSchema] | None = None,
    ) -> ChatResponse:
        """Return the next reply.

        Args:
            messages: The conversation. Ignored.
            system: The system instruction. Ignored.
            tools: Tools the model may call. Ignored.

        Returns:
            The next reply.
        """
        return next(self.responses)


def _search_music(query: str) -> str:
    """Search for music.

    Args:
        query: What to search for.

    Returns:
        The query.
    """
    return query


def test_identical_calls_get_different_evidence_ids() -> None:
    """The same call twice, with the same call ID, gets E1 then E2."""
    settings = Settings()
    call = ToolCall(id="gemini-0-1", name="search_music", arguments={"query": "x"})
    llm = _ScriptedLLM(
        [
            ChatResponse(tool_calls=[call]),
            ChatResponse(tool_calls=[call]),
            ChatResponse(text="done"),
        ]
    )
    tools = ToolRegistry()
    tools.register_tool("search_music", _search_music)
    middleware = MiddlewareRegistry().register_middleware(
        ToolResultSanitizer(settings)
    )
    agent = Agent(
        settings, tools, cast(LLMService, llm), "Help.", middleware=middleware
    )
    state = RunState.begin_run("q")

    agent.run_loop("q", state=state)

    results = state.list_events(TOOL_RESULT)
    assert [e.data for e in results] == [
        {"call_id": "gemini-0-1", "evidence_id": "E1"},
        {"call_id": "gemini-0-1", "evidence_id": "E2"},
    ]
    assert [e.text.split("\n")[0] for e in results] == [
        '<tool_result id="E1">',
        '<tool_result id="E2">',
    ]

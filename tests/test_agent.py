"""Tests for the evidence IDs and the claims answer of the agent loop."""

from __future__ import annotations

from typing import cast

from pydantic import BaseModel

from agent.agent import Agent
from agent.answer import Answer
from agent.event_store import (
    AGENT_MESSAGE,
    INJECTED_MESSAGE,
    TOOL_RESULT,
    USER_MESSAGE,
    RunState,
)
from agent.guardrails import GroundingGate, ToolResultSanitizer
from agent.llm_service import LLMService
from agent.middleware import MiddlewareRegistry
from agent.prompts import PromptRegistry
from agent.providers import ChatResponse, Message, ToolCall
from agent.tool_registry import ToolRegistry, ToolSchema
from src.config import Settings
from tests.fakes import FakeLLM


class _ScriptedLLM:
    """Reply with fixed responses, one per call."""

    build_user_message = staticmethod(LLMService.build_user_message)

    def __init__(self, responses: list[ChatResponse]) -> None:
        """Set the replies.

        Args:
            responses: The replies, in order.
        """
        self.responses = iter(responses)
        self.text_formats: list[type[BaseModel] | None] = []
        self.tools: list[list[ToolSchema] | None] = []

    def send_chat(
        self,
        messages: list[Message],
        system: str | None = None,
        tools: list[ToolSchema] | None = None,
        text_format: type[BaseModel] | None = None,
    ) -> ChatResponse:
        """Record the tools and answer shape, then return the next reply.

        Args:
            messages: The conversation. Ignored.
            system: The system instruction. Ignored.
            tools: Tools the model may call.
            text_format: The required answer shape.

        Returns:
            The next reply.
        """
        self.text_formats.append(text_format)
        self.tools.append(tools)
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
    middleware = MiddlewareRegistry().register_middleware(ToolResultSanitizer(settings))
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


def test_last_step_offers_no_tools() -> None:
    """On the last step the model gets no tools, so it must answer."""
    call = ToolCall(id="c1", name="search_music", arguments={"query": "x"})
    llm = _ScriptedLLM([ChatResponse(tool_calls=[call]), ChatResponse(text="done")])
    tools = ToolRegistry()
    tools.register_tool("search_music", _search_music)
    agent = Agent(Settings(), tools, cast(LLMService, llm), "Help.")
    state = RunState.begin_run("q")

    answer = agent.run_loop("q", state=state, max_steps=2)

    assert answer == "done"
    assert [offered is None for offered in llm.tools] == [False, True]
    assert state.count_events("last_step") == 1


_CLAIMS = (
    '{"claims": [{"starts": "paragraph", "text": "It came out in 2026.",'
    ' "fact_included": true, "sources": ["E1"]},'
    ' {"starts": "paragraph", "text": "Want more?", "fact_included": false,'
    ' "sources": []}]}'
)


def _ask_once(text: str, answer_as_claims: bool) -> tuple[str, RunState, _ScriptedLLM]:
    """Run one question that the model answers with the given text.

    Args:
        text: The model's final message.
        answer_as_claims: Whether the agent answers as claims.

    Returns:
        The returned answer, the run and the fake model.
    """
    llm = _ScriptedLLM([ChatResponse(text=text)])
    agent = Agent(
        Settings(),
        ToolRegistry(),
        cast(LLMService, llm),
        "Help.",
        answer_as_claims=answer_as_claims,
    )
    state = RunState.begin_run("q")
    return agent.run_loop("q", state=state), state, llm


def test_claims_answer_returns_joined_text() -> None:
    """The user gets the claims' text, and the history keeps the claims."""
    answer, state, llm = _ask_once(_CLAIMS, answer_as_claims=True)

    assert answer == "It came out in 2026.\n\nWant more?"
    assert llm.text_formats == [Answer]
    assert [e.text for e in state.list_events(AGENT_MESSAGE)] == [_CLAIMS]
    assert not state.has_event("answer_unparsed")


def test_unparsed_answer_returns_raw_text() -> None:
    """A message that is not claims comes back as is, with an event."""
    answer, state, _ = _ask_once("Hi there!", answer_as_claims=True)

    assert answer == "Hi there!"
    assert [e.text for e in state.list_events("answer_unparsed")] == ["Hi there!"]


def test_plain_agent_skips_claims() -> None:
    """Without claims, no shape is asked for and the message is not read."""
    answer, state, llm = _ask_once(_CLAIMS, answer_as_claims=False)

    assert answer == _CLAIMS
    assert llm.text_formats == [None]
    assert not state.has_event("answer_unparsed")


def test_unfixed_save_claim_is_left_out() -> None:
    """Trace c517ed8c: "I've saved…" with no tool call goes back, then is cut."""
    settings = Settings().model_copy(
        update={"grounding_enforce": True, "grounding_max_rounds": 2}
    )
    prompts = PromptRegistry(settings.prompts_dir)
    llm = FakeLLM(
        '{"claims": [{"starts": "paragraph", "text": "Great pick!",'
        ' "fact_included": false, "sources": []},'
        ' {"starts": "inline", "text": "I\'ve saved Avril Lavigne as your favorite.",'
        ' "fact_included": true, "sources": []}]}'
    )
    middleware = MiddlewareRegistry().register_middleware(
        GroundingGate(settings, prompts, None)
    )
    agent = Agent(
        settings,
        ToolRegistry(),
        cast(LLMService, llm),
        "Help.",
        middleware=middleware,
        answer_as_claims=True,
    )
    question = "take note that my favorite artist is avril lavigne"
    state = RunState.begin_run(question)

    answer = agent.run_loop(question, state=state)

    assert answer == f"Great pick!\n\n{prompts.get_prompt('grounding_removed')}"
    assert len(llm.calls) == 3
    injected = state.list_events(INJECTED_MESSAGE)
    assert len(injected) == 2
    assert "I've saved Avril Lavigne" in injected[0].text
    assert "Find evidence with a tool and cite its ID" in injected[0].text
    unrecorded = state.event_store.list_unrecorded()
    assert [e.kind for e in unrecorded].count(USER_MESSAGE) == 1
    assert INJECTED_MESSAGE not in {e.kind for e in unrecorded}

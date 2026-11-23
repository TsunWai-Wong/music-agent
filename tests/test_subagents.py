"""Tests for sub-agents, which read only their own run's history."""

from __future__ import annotations

from typing import cast

from agent.agent import Agent
from agent.event_store import USER_MESSAGE, RunState
from agent.llm_service import LLMService
from agent.providers import Message
from agent.subagents import SubAgentRegistry, SubTask
from agent.tool_registry import ToolRegistry
from src.config import Settings
from tests.fakes import FakeLLM


def test_child_history_holds_only_its_run() -> None:
    """A child's history holds its brief, not the parent's question."""
    parent = RunState.begin_run("q")
    parent.record_message(USER_MESSAGE, Message(role="user", text="PARENT question"))
    child = parent.create_child("brief")
    child.record_message(USER_MESSAGE, Message(role="user", text="CHILD brief"))

    assert [e.text for e in child.list_history()] == ["CHILD brief"]


def test_parent_history_skips_sub_agent_events() -> None:
    """After start_agent() runs, the parent's history holds only its own turns."""
    settings = Settings()
    registry = SubAgentRegistry(settings).register_agent(
        "helper",
        lambda: Agent(
            settings, ToolRegistry(), cast(LLMService, FakeLLM("done")), "Help."
        ),
    )
    parent = RunState.begin_run("q")
    parent.record_message(USER_MESSAGE, Message(role="user", text="PARENT question"))

    registry.start_agent("helper", SubTask(task="CHILD brief"), parent)

    assert [e.text for e in parent.list_history()] == ["PARENT question"]


def test_expose_as_tool_names_tool() -> None:
    """An exposed sub-agent's tool name starts with delegate_agent_."""
    settings = Settings()
    registry = SubAgentRegistry(settings).register_agent(
        "helper",
        lambda: Agent(
            settings, ToolRegistry(), cast(LLMService, FakeLLM("done")), "Help."
        ),
    )
    tools = ToolRegistry()

    registry.expose_as_tool(tools, "helper")

    assert [schema.name for schema in tools.get_schemas()] == ["delegate_agent_helper"]

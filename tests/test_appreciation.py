"""Tests for the appreciation sub-agent."""

import pytest

from agent.agent import Agent
from agent.event_store import RunState
from agent.prompts import PromptRegistry
from agent.subagents import SubAgentRegistry, SubTask
from agent.tool_registry import ToolRegistry
from src import main
from src.config import Settings
from src.core.schema import JsonObject
from src.services import Services, build_services
from src.tools import register_appreciation_tools, register_subagent_tools
from tests.fakes import FakeLLM


@pytest.fixture
def settings() -> Settings:
    """Return the application settings.

    Returns:
        The settings.
    """
    return Settings()


@pytest.fixture
def services(settings: Settings) -> Services:
    """Return the services for the default user.

    Args:
        settings: Application settings.

    Returns:
        The services.
    """
    return build_services(settings, settings.memory_default_user_id)


@pytest.fixture
def arguments() -> JsonObject:
    """Return the arguments of one delegate_agent_appreciation call.

    Returns:
        The arguments.
    """
    return {
        "title": "Bohemian Rhapsody",
        "artist": "Queen",
        "kind": "song",
        "question": "What should I listen for in the opera section?",
        "thoroughness": "medium",
        "listener": "Knows it from the film. Likes prog rock. Writes in Cantonese.",
    }


def _build_tools(settings: Settings, subagents: SubAgentRegistry) -> ToolRegistry:
    """Return a registry with the sub-agent tools.

    Args:
        settings: Application settings.
        subagents: The registry that holds the sub-agents.

    Returns:
        The registry.
    """
    tools = ToolRegistry()
    register_subagent_tools(tools, subagents, settings.appreciation_agent_name)
    return tools


def test_appreciation_tools_are_read_only(services: Services) -> None:
    """Only the read-only research tools are added, and all are parallel-safe."""
    tools = ToolRegistry()
    register_appreciation_tools(tools, services)

    names = {schema.name for schema in tools.get_schemas()}

    assert names == {
        "web_search",
        "search_news",
        "fetch_webpage",
        "search_music",
        "get_credits",
        "find_covers",
        "find_live",
        "analyze_audio",
    }
    assert all(tools.is_parallel_safe(name) for name in names)


def test_start_agent_returns_report(
    settings: Settings, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    """start_agent() runs the sub-agent with its own prompt and returns its text."""
    llm = FakeLLM("report")
    monkeypatch.setattr(main, "LLMService", lambda _settings: llm)
    prompts = PromptRegistry(settings.prompts_dir)
    subagents = main.build_subagents(settings, prompts, services)

    result = subagents.start_agent(
        settings.appreciation_agent_name,
        SubTask(task="Help a listener appreciate the song Bohemian Rhapsody."),
        RunState.begin_run("q"),
    ).get_result()

    assert result.ok
    assert result.text == "report"
    assert llm.calls[0][0] == prompts.get_prompt("appreciation")


def test_delegate_tool_schema(settings: Settings, services: Services) -> None:
    """The tool hides state, needs every field but listener, and runs in parallel."""
    prompts = PromptRegistry(settings.prompts_dir)
    tools = _build_tools(settings, main.build_subagents(settings, prompts, services))

    schema = tools.get_schemas()[0]
    params = schema.parameters

    assert schema.name == "delegate_agent_appreciation"
    assert params.required == ["title", "artist", "kind", "question", "thoroughness"]
    assert "state" not in params.properties
    assert params.properties["kind"].enum == ["song", "album"]
    assert params.properties["thoroughness"].enum == ["quick", "medium", "deep"]
    assert tools.is_parallel_safe(schema.name)


def test_delegate_tool_sends_brief(
    settings: Settings,
    services: Services,
    arguments: JsonObject,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool turns its fields into the brief and returns the report."""
    llm = FakeLLM("report")
    monkeypatch.setattr(main, "LLMService", lambda _settings: llm)
    prompts = PromptRegistry(settings.prompts_dir)
    tools = _build_tools(settings, main.build_subagents(settings, prompts, services))

    output = tools.dispatch_call(
        "delegate_agent_appreciation", arguments, RunState.begin_run("q")
    )

    assert output == "report"
    assert llm.calls[0][1][0].text == (
        'Help a listener appreciate the song "Bohemian Rhapsody" by Queen.\n'
        "Thoroughness: medium\n"
        "\n"
        "[Context]\n"
        "Knows it from the film. Likes prog rock. Writes in Cantonese.\n"
        "\n"
        "[Input: question]\n"
        "What should I listen for in the opera section?"
    )


def test_delegate_tool_returns_error(
    settings: Settings, arguments: JsonObject
) -> None:
    """A failed sub-agent gives its error, not empty text."""

    def build_failing_agent() -> Agent:
        """Fail to build the sub-agent.

        Returns:
            Never returns.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("boom")

    subagents = SubAgentRegistry(settings).register_agent(
        settings.appreciation_agent_name, build_failing_agent
    )
    tools = _build_tools(settings, subagents)

    output = tools.dispatch_call(
        "delegate_agent_appreciation", arguments, RunState.begin_run("q")
    )

    assert output == "Error: RuntimeError: boom"

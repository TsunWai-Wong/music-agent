"""Tests for the appreciation sub-agent."""

import pytest

from agent.event_store import RunState
from agent.prompts import PromptRegistry
from agent.subagents import SubTask
from agent.tool_registry import ToolRegistry
from src import main
from src.config import Settings
from src.services import Services, build_services
from src.tools import register_appreciation_tools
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

"""Tests for the agent built for each scheduled run."""

import datetime as dt
from pathlib import Path

import pytest

from agent.agent import Agent
from agent.prompts import PromptRegistry
from agent.session import Session
from agent.skills import SkillRegistry
from scheduler import OutcomeSink
from src import main
from src.config import Settings, SkillScriptBackend
from tests.fakes import FakeLLM

_SKILL_DOC = "---\nname: demo\ndescription: A test skill.\n---\nDo the thing.\n"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Return settings with one temp skill named demo and host scripts.

    Args:
        tmp_path: Holds the skills folder.

    Returns:
        The settings.
    """
    skill_dir = tmp_path / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(_SKILL_DOC)
    return Settings().model_copy(
        update={
            "skills_dir": tmp_path / "skills",
            "skill_script_backend": SkillScriptBackend.HOST,
        }
    )


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> FakeLLM:
    """Make src.main build a fake LLM that always replies "done".

    Args:
        monkeypatch: Replaces LLMService in src.main.

    Returns:
        The fake LLM.
    """
    fake = FakeLLM("done")
    monkeypatch.setattr(main, "LLMService", lambda _settings: fake)
    return fake


def _build_agent(settings: Settings, skills: SkillRegistry, sink: OutcomeSink) -> Agent:
    """Build a scheduled agent for the default user.

    Args:
        settings: Application settings.
        skills: The shared skill catalog.
        sink: Takes the run's verdict.

    Returns:
        The agent.
    """
    prompts = PromptRegistry(settings.prompts_dir)
    return main.build_scheduled_agent(
        settings, prompts, skills, settings.memory_default_user_id, sink
    )


@pytest.mark.usefixtures("llm")
def test_tools_add_report_and_skip_memory(settings: Settings) -> None:
    """The agent has the music, skill and report tools, but no memory tools."""
    agent = _build_agent(settings, SkillRegistry(settings), OutcomeSink())
    names = {schema.name for schema in agent.tools.get_schemas()}
    assert {
        "search_music",
        "load_skill",
        "unload_skill",
        "run_skill_script",
        "report_outcome",
    } <= names
    assert not {"list_facts", "search_memory"} & names


@pytest.mark.usefixtures("llm")
def test_report_tool_fills_given_sink(settings: Settings) -> None:
    """Calling report_outcome stores the verdict in the sink passed in."""
    sink = OutcomeSink()
    agent = _build_agent(settings, SkillRegistry(settings), sink)
    agent.tools.dispatch_call(
        "report_outcome", {"status": "alert", "title": "New album", "body": "Out now"}
    )
    assert sink.outcome is not None
    assert sink.outcome.status == "alert"


def test_instruction_is_music_then_report(settings: Settings, llm: FakeLLM) -> None:
    """The system prompt starts with the dated music prompt, then the report prompt."""
    prompts = PromptRegistry(settings.prompts_dir)
    agent = _build_agent(settings, SkillRegistry(settings), OutcomeSink())
    agent.run_loop("Check for new releases.", session=Session.begin_session())
    music = prompts.get_prompt("music", today=dt.date.today().isoformat())
    system = llm.calls[0][0]
    assert system is not None
    assert system.startswith(f"{music}\n\n{prompts.get_prompt('report')}")


@pytest.mark.usefixtures("llm")
def test_each_run_gets_own_skills(settings: Settings) -> None:
    """A skill loaded in one run is not loaded in the next run or the catalog."""
    skills = SkillRegistry(settings)
    first = _build_agent(settings, skills, OutcomeSink())
    first.tools.dispatch_call("load_skill", {"name": "demo"})
    second = _build_agent(settings, skills, OutcomeSink())
    assert first.skills is not None and first.skills.is_loaded("demo")
    assert second.skills is not None and not second.skills.is_loaded("demo")
    assert not skills.is_loaded("demo")


@pytest.mark.usefixtures("llm")
def test_middleware_has_no_guard_or_writer(settings: Settings) -> None:
    """Only the tool result sanitizer runs. No input guard, no memory writer."""
    agent = _build_agent(settings, SkillRegistry(settings), OutcomeSink())
    stack = agent.middleware.describe_stack()
    assert "ToolResultSanitizer" in stack
    assert "InputGuard" not in stack
    assert "MemoryWriter" not in stack

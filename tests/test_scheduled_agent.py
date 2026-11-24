"""Tests for the agent built for each scheduled run."""

import datetime as dt
from pathlib import Path

import pytest

from agent.agent import Agent
from agent.event_store import RunState
from agent.middleware import CONTINUE, Decision, Middleware
from agent.prompts import PromptRegistry
from agent.session import Session
from agent.skills import SkillRegistry
from src import main
from src.config import Settings, SkillScriptBackend
from src.services import build_services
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


class _Marker(Middleware):
    """A run middleware that does nothing, to find in the stack."""

    def on_run_end(self, state: RunState, answer: str) -> Decision:
        """Do nothing.

        Args:
            state: The current run.
            answer: The final answer.

        Returns:
            CONTINUE.
        """
        return CONTINUE


def _watch_charts(query: str) -> str:
    """Watch the charts.

    Args:
        query: What to watch.
    """
    return query


def _build_agent(
    settings: Settings,
    skills: SkillRegistry,
    with_run_parts: bool = False,
) -> Agent:
    """Build a scheduled agent for the default user.

    Args:
        settings: Application settings.
        skills: The shared skill catalog.
        with_run_parts: Add a run tool and a run middleware.

    Returns:
        The agent.
    """
    prompts = PromptRegistry(settings.prompts_dir)
    user_id = settings.memory_default_user_id
    return main.build_scheduled_agent(
        settings,
        prompts,
        skills,
        build_services(settings, user_id),
        user_id,
        [_watch_charts] if with_run_parts else [],
        [_Marker()] if with_run_parts else [],
    )


@pytest.mark.usefixtures("llm")
def test_tools_skip_memory(settings: Settings) -> None:
    """The agent has the music and skill tools, but no memory tools."""
    agent = _build_agent(settings, SkillRegistry(settings))
    names = {schema.name for schema in agent.tools.get_schemas()}
    assert {
        "search_music",
        "fetch_webpage",
        "load_skill",
        "unload_skill",
        "run_skill_script",
    } <= names
    assert not {"list_facts", "search_memory", "report_outcome"} & names


@pytest.mark.usefixtures("llm")
def test_run_tools_and_middleware_are_added(settings: Settings) -> None:
    """The tools and middleware of one run join the agent."""
    agent = _build_agent(settings, SkillRegistry(settings), with_run_parts=True)
    names = {schema.name for schema in agent.tools.get_schemas()}
    assert "_watch_charts" in names
    assert "_Marker" in agent.middleware.describe_stack()


def test_instruction_is_music_then_scheduled(settings: Settings, llm: FakeLLM) -> None:
    """The system prompt starts with the dated music prompt, then the scheduled one."""
    prompts = PromptRegistry(settings.prompts_dir)
    agent = _build_agent(settings, SkillRegistry(settings))
    agent.run_loop("Check for new releases.", session=Session.begin_session())
    music = prompts.get_prompt(
        "music",
        today=dt.date.today().isoformat(),
        max_steps=str(settings.agent_max_steps),
    )
    system = llm.calls[0][0]
    assert system is not None
    assert system.startswith(f"{music}\n\n{prompts.get_prompt('scheduled')}")


@pytest.mark.usefixtures("llm")
def test_each_run_gets_own_skills(settings: Settings) -> None:
    """A skill loaded in one run is not loaded in the next run or the catalog."""
    skills = SkillRegistry(settings)
    first = _build_agent(settings, skills)
    first.tools.dispatch_call("load_skill", {"name": "demo"})
    second = _build_agent(settings, skills)
    assert first.skills is not None and first.skills.is_loaded("demo")
    assert second.skills is not None and not second.skills.is_loaded("demo")
    assert not skills.is_loaded("demo")


@pytest.mark.usefixtures("llm")
def test_middleware_has_no_guard_or_writer(settings: Settings) -> None:
    """Only the tool result sanitizer runs. No input guard, no memory writer."""
    agent = _build_agent(settings, SkillRegistry(settings))
    stack = agent.middleware.describe_stack()
    assert "ToolResultSanitizer" in stack
    assert "InputGuard" not in stack
    assert "MemoryWriter" not in stack


@pytest.mark.usefixtures("llm")
def test_plain_answer_still_ends_with_done(settings: Settings) -> None:
    """A scheduled answer that is not claims comes back as is."""
    agent = _build_agent(settings, SkillRegistry(settings))

    answer = agent.run_loop("Check for new releases.", session=Session.begin_session())

    assert answer == "done"

"""Ask the music agent questions from the command line."""

import datetime as dt
import logging
import readline  # noqa: F401  Lets input() erase whole Chinese characters.
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast

import psycopg

from agent.agent import Agent, AgentLoopError
from agent.decider import Decider, build_decider
from agent.docker_sandbox import DockerSandbox
from agent.guardrails import GroundingGate, InputGuard, ToolResultSanitizer
from agent.llm_service import LLMService
from agent.memory import MemoryTools, MemoryWriter, UserMemoryStore, build_memory
from agent.middleware import Middleware, MiddlewareRegistry
from agent.monitoring import setup_tracing
from agent.prompts import PromptRegistry
from agent.providers.fallback import AllModelsFailed
from agent.session import Session
from agent.skill_scripts import HostScriptBackend, ScriptBackend, SkillScriptRunner
from agent.skills import SkillRegistry
from agent.subagents import SubAgentRegistry
from agent.tool_registry import ToolRegistry
from src.config import Settings, SkillScriptBackend
from src.services import Services, build_services
from src.tools import (
    register_all,
    register_appreciation_tools,
    register_subagent_tools,
)

logger = logging.getLogger(__name__)


def _build_memory(
    settings: Settings, prompts: PromptRegistry
) -> tuple[MemoryWriter, UserMemoryStore] | None:
    """Return the memory writer and store, or None to run without memory."""
    if settings.database_url is None:
        logger.warning("DATABASE_URL is not set; running without memory.")
        return None
    try:
        return build_memory(settings, prompts)
    except psycopg.OperationalError as error:
        logger.warning("Postgres is unavailable; running without memory. %s", error)
        return None


def _build_decider(settings: Settings) -> Decider | None:
    """Return the decider, or None when DECIDER_URL is not set.

    Args:
        settings: Application settings.

    Returns:
        The decider, or None.
    """
    if settings.decider_url is None:
        logger.warning(
            "DECIDER_URL is not set; user messages are not checked, "
            "and claims are only checked with code."
        )
        return None
    return build_decider(settings)


def _build_input_guard(
    settings: Settings,
    decider: Decider | None,
    llm: LLMService,
    prompts: PromptRegistry,
) -> InputGuard | None:
    """Return the input guard, or None when it is off.

    Args:
        settings: Application settings.
        decider: Labels user messages. None turns the guard off.
        llm: Writes the refusal.
        prompts: Where the guard and refusal prompts are read from.

    Returns:
        The guard, or None if guard_enabled is off or there is no decider.
    """
    if not settings.guard_enabled:
        logger.warning("guard_enabled is off; user messages are not checked.")
        return None
    if decider is None:
        return None
    return InputGuard(settings, decider, llm, prompts)


def _build_script_backend(settings: Settings) -> ScriptBackend:
    """Return the backend that SKILL_SCRIPT_BACKEND picks."""
    if settings.skill_script_backend is SkillScriptBackend.DOCKER:
        return DockerSandbox(settings)
    return HostScriptBackend(settings)


def _build_tools(
    settings: Settings, skills: SkillRegistry, services: Services, user_id: str
) -> ToolRegistry:
    """Return the music tools, the skill tools and the skill-script tool.

    Args:
        settings: Application settings.
        skills: The registry the skill tools load into.
        services: The services behind the music tools.
        user_id: Whose skill scripts the tools run.

    Returns:
        The tools.
    """
    tools = ToolRegistry()
    register_all(tools, services)
    tools.register_tool("load_skill", skills.load_skill)
    tools.register_tool("unload_skill", skills.unload_skill)
    scripts = SkillScriptRunner(
        settings,
        skills,
        _build_script_backend(settings),
        cast(Path, Settings.model_config["env_file"]),
        user_id,
    )
    tools.register_tool("run_skill_script", scripts.run_skill_script)
    return tools


def build_appreciation_agent(
    settings: Settings, prompts: PromptRegistry, services: Services
) -> Agent:
    """Build the sub-agent that researches one song or album.

    It has only read-only research tools, and no skills, memory or guard.

    Args:
        settings: Application settings.
        prompts: Where the appreciation prompt is read from.
        services: The services behind the research tools.

    Returns:
        The agent.
    """
    tools = ToolRegistry()
    register_appreciation_tools(tools, services)
    middleware = MiddlewareRegistry()
    middleware.register_middleware(ToolResultSanitizer(settings))
    return Agent(
        settings,
        tools,
        LLMService(settings),
        prompts.get_prompt("appreciation"),
        middleware=middleware,
    )


def build_subagents(
    settings: Settings, prompts: PromptRegistry, services: Services
) -> SubAgentRegistry:
    """Build the registry of sub-agents the main agent can start.

    Args:
        settings: Application settings.
        prompts: Where the sub-agent prompts are read from.
        services: The services behind the sub-agent tools.

    Returns:
        The registry.
    """
    return SubAgentRegistry(settings).register_agent(
        settings.appreciation_agent_name,
        lambda: build_appreciation_agent(settings, prompts, services),
    )


def build_agent(
    settings: Settings,
    prompts: PromptRegistry,
    memory: tuple[MemoryWriter, UserMemoryStore] | None,
) -> Agent:
    """Build the agent with every music tool, the skills and the memory.

    Args:
        settings: Application settings.
        prompts: Where the system prompt is read from.
        memory: The memory writer and store. None runs without memory.

    Returns:
        The agent.
    """
    user_id = settings.memory_default_user_id
    skills = SkillRegistry(settings)
    services = build_services(settings, user_id)
    tools = _build_tools(settings, skills, services, user_id)
    subagents = build_subagents(settings, prompts, services)
    register_subagent_tools(tools, subagents, settings.appreciation_agent_name)
    llm = LLMService(settings)
    middleware = MiddlewareRegistry()
    decider = _build_decider(settings)
    guard = _build_input_guard(settings, decider, llm, prompts)
    if guard:
        middleware.register_middleware(guard, cost=2)
    store = None
    if memory:
        writer, store = memory
        # Before the sanitizer, so it reads the raw tool output.
        middleware.register_middleware(writer)
        memory_tools = MemoryTools(
            store,
            user_id,
            settings.memory_search_limit,
            settings.memory_search_threshold,
        )
        tools.register_tool("list_facts", memory_tools.list_facts)
        tools.register_tool("search_memory", memory_tools.search_memory)
    middleware.register_middleware(ToolResultSanitizer(settings))
    middleware.register_middleware(GroundingGate(settings, prompts, decider))
    return Agent(
        settings,
        tools,
        llm,
        prompts.get_prompt(
            "music",
            today=dt.date.today().isoformat(),
            max_steps=str(settings.agent_max_steps),
        ),
        skills=skills,
        middleware=middleware,
        memories=store,
        user_id=user_id,
        answer_as_claims=True,
    )


def build_scheduled_agent(
    settings: Settings,
    prompts: PromptRegistry,
    skills: SkillRegistry,
    services: Services,
    user_id: str,
    run_tools: Sequence[Callable[..., str]],
    run_middleware: Sequence[Middleware],
) -> Agent:
    """Build a fresh agent for one scheduled run.

    It has no input guard and no memory. Build a new one for every run.

    Args:
        settings: Application settings.
        prompts: Where the music and scheduled prompts are read from.
        skills: The shared skill catalog. The run gets its own fork.
        services: The services behind the music tools.
        user_id: Whose skill scripts the run runs.
        run_tools: Tools only this run has, such as its monitor tools.
        run_middleware: Middleware only this run has, such as its notify gate.

    Returns:
        The agent.
    """
    run_skills = skills.fork_registry()
    tools = _build_tools(settings, run_skills, services, user_id)
    for tool in run_tools:
        tools.register_tool(tool.__name__, tool)
    music = prompts.get_prompt(
        "music",
        today=dt.date.today().isoformat(),
        max_steps=str(settings.agent_max_steps),
    )
    middleware = MiddlewareRegistry()
    for run_mw in run_middleware:
        middleware.register_middleware(run_mw)
    middleware.register_middleware(ToolResultSanitizer(settings))
    return Agent(
        settings,
        tools,
        LLMService(settings),
        f"{music}\n\n{prompts.get_prompt('scheduled')}",
        skills=run_skills,
        middleware=middleware,
        answer_as_claims=True,
    )


def _ask_agent(agent: Agent, session: Session, question: str) -> str:
    """Return the agent's answer, or a short note if it could not answer."""
    try:
        return agent.run_loop(question, session=session)
    except AgentLoopError as error:
        return f"Stopped: {error}"
    except AllModelsFailed as error:
        return f"No model could answer: {error}"


def _save_memories(writer: MemoryWriter, session: Session) -> None:
    """Save the turns not saved yet, and wait for every save to finish."""
    # The writer only saves every few turns, so a short chat needs this.
    if session.event_store.list_unrecorded():
        print("Saving memories…")
        writer.flush_turns(session.begin_run("exit"), "exit")
    writer.wait_for_flush()


def run_chat(agent: Agent, writer: MemoryWriter | None) -> None:
    """Answer questions in one session until the user quits.

    Args:
        agent: The agent that answers.
        writer: Saves memories when the chat ends. None skips saving.
    """
    session = Session.begin_session()
    try:
        while True:
            question = input("> ").strip()
            if question:
                print(_ask_agent(agent, session, question))
    except (EOFError, KeyboardInterrupt):
        print()
    if writer:
        _save_memories(writer, session)


def main() -> None:
    """Start tracing, memory, the agent and the question loop."""
    settings = Settings()
    setup_tracing(settings)
    prompts = PromptRegistry(settings.prompts_dir)
    memory = _build_memory(settings, prompts)
    writer = memory[0] if memory and settings.memory_enabled else None
    run_chat(build_agent(settings, prompts, memory), writer)


if __name__ == "__main__":
    main()

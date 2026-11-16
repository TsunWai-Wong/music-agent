"""Ask the music agent questions from the command line."""

import datetime as dt

from agent.agent import Agent, AgentLoopError
from agent.guardrails import ToolResultSanitizer
from agent.llm_service import LLMService
from agent.middleware import MiddlewareRegistry
from agent.monitoring import setup_tracing
from agent.prompts import PromptRegistry
from agent.providers.fallback import AllModelsFailed
from agent.session import Session
from agent.tool_registry import ToolRegistry
from src.config import Settings
from src.services import build_services
from src.tools import register_all


def build_agent(settings: Settings) -> Agent:
    """Build the agent with every music tool.

    Args:
        settings: Application settings.

    Returns:
        The agent.
    """
    tools = ToolRegistry()
    register_all(tools, build_services(settings))
    middleware = MiddlewareRegistry()
    middleware.register_middleware(ToolResultSanitizer(settings))
    prompts = PromptRegistry(settings.prompts_dir)
    return Agent(
        settings,
        tools,
        LLMService(settings),
        prompts.get_prompt("music", today=dt.date.today().isoformat()),
        middleware=middleware,
    )


def _ask_agent(agent: Agent, session: Session, question: str) -> str:
    """Return the agent's answer, or a short note if it could not answer."""
    try:
        return agent.run_loop(question, session=session)
    except AgentLoopError as error:
        return f"Stopped: {error}"
    except AllModelsFailed as error:
        return f"No model could answer: {error}"


def run_chat(agent: Agent) -> None:
    """Answer questions in one session until the user quits.

    Args:
        agent: The agent that answers.
    """
    session = Session.begin_session()
    try:
        while True:
            question = input("> ").strip()
            if question:
                print(_ask_agent(agent, session, question))
    except (EOFError, KeyboardInterrupt):
        print()


def main() -> None:
    """Start tracing, the agent and the question loop."""
    settings = Settings()
    setup_tracing(settings)
    run_chat(build_agent(settings))


if __name__ == "__main__":
    main()

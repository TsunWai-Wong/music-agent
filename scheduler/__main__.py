"""Start the scheduler: `uv run python -m scheduler`. Ctrl-C stops it."""

import logging
from functools import partial

from agent.decider import build_decider
from agent.llm_service import LLMService
from agent.monitoring import setup_tracing
from agent.prompts import PromptRegistry
from agent.skills import SkillRegistry
from agent.tool_registry import ToolRegistry
from src.config import Settings
from src.main import build_scheduled_agent
from src.services import build_services
from src.tools import register_all

from .models import SentMessage
from .monitor import Monitor
from .notify_gate import NotifyGate
from .novelty import DeciderNovelty, LLMNovelty, NoveltyRater
from .scheduler import Scheduler
from .store import PostgresStore
from .task import AgentRun, ScheduledTask
from .task_file import TaskSpec, load_tasks

logger = logging.getLogger(__name__)


def _build_task(
    spec: TaskSpec,
    settings: Settings,
    prompts: PromptRegistry,
    skills: SkillRegistry,
    rater: NoveltyRater,
) -> ScheduledTask:
    """Turn one task from the file into a task the scheduler runs.

    Args:
        spec: The task from the file.
        settings: Application settings.
        prompts: Where the agent's prompts are read from.
        skills: The shared skill catalog. Each run gets its own fork.
        rater: Gives a when_new answer its novelty score.

    Returns:
        The task.

    Raises:
        ValueError: The channel is webhook and SCHEDULER_WEBHOOK_URL is not set.
    """
    user_id = spec.user_id or settings.memory_default_user_id
    return ScheduledTask(
        id=spec.id,
        trigger=spec.build_trigger(),
        prompt=spec.prompt,
        channel=spec.build_channel(settings),
        user_id=user_id,
        build_run=partial(_build_run, spec, settings, prompts, skills, rater, user_id),
    )


def _build_run(
    spec: TaskSpec,
    settings: Settings,
    prompts: PromptRegistry,
    skills: SkillRegistry,
    rater: NoveltyRater,
    user_id: str,
    store: PostgresStore,
    recent: list[SentMessage],
) -> AgentRun:
    """Build the agent of one run, with its monitor tools and notify gate.

    Args:
        spec: The task from the file.
        settings: Application settings.
        prompts: Where the agent's prompts are read from.
        skills: The shared skill catalog. The run gets its own fork.
        rater: Gives a when_new answer its novelty score.
        user_id: Whose Spotify and skill scripts the run uses.
        store: Read by the monitor tools.
        recent: Messages already sent for the task, newest first.

    Returns:
        The run's agent and monitor.
    """
    services = build_services(settings, user_id)
    monitored = ToolRegistry()
    register_all(monitored, services)
    monitor = Monitor(
        spec.id,
        store,
        monitored,
        services.webpages,
        settings.url_tracking_params,
        settings.scheduler_webpage_diff_context_lines,
        settings.scheduler_webpage_diff_max_chars,
        settings.fetch_webpage_max_chars,
    )
    gate = NotifyGate(
        spec.notify,
        recent,
        rater,
        settings.scheduler_novelty_threshold,
        prompts,
        settings.scheduler_recent_message_max_chars,
    )
    agent = build_scheduled_agent(
        settings,
        prompts,
        skills,
        services,
        user_id,
        [monitor.monitor_tool, monitor.monitor_webpage],
        [gate],
    )
    return AgentRun(agent=agent, monitor=monitor)


def _build_rater(settings: Settings, prompts: PromptRegistry) -> NoveltyRater:
    """Return the decider rater, or the model rater when there is no decider.

    Args:
        settings: Application settings.
        prompts: Where the novelty question is read from.

    Returns:
        The rater.
    """
    instructions = prompts.get_prompt("novelty")
    max_chars = settings.scheduler_recent_message_max_chars
    if settings.decider_url:
        return DeciderNovelty(build_decider(settings), instructions, max_chars)
    logger.warning("DECIDER_URL is not set; the model rates novelty instead.")
    return LLMNovelty(
        partial(LLMService, settings),
        instructions,
        settings.llm_timeout_seconds,
        max_chars,
    )


def main() -> None:
    """Load the tasks and run them until Ctrl-C.

    Raises:
        SystemExit: The task file is missing or invalid.
    """
    settings = Settings()
    logging.basicConfig(level=settings.scheduler_log_level)
    path = settings.scheduler_tasks_path
    prompts = PromptRegistry(settings.prompts_dir)
    skills = SkillRegistry(settings)
    rater = _build_rater(settings, prompts)
    try:
        tasks = tuple(
            _build_task(spec, settings, prompts, skills, rater)
            for spec in load_tasks(path)
        )
    except (OSError, ValueError) as error:
        raise SystemExit(f"Cannot load {path}: {error}") from error

    setup_tracing(settings)
    Scheduler(settings, PostgresStore(settings), tasks).run_forever()


if __name__ == "__main__":
    main()

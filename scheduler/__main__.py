"""Start the scheduler: `uv run python -m scheduler`. Ctrl-C stops it."""

import logging
from functools import partial

from agent.monitoring import setup_tracing
from agent.prompts import PromptRegistry
from agent.skills import SkillRegistry
from src.config import Settings
from src.main import build_scheduled_agent

from .scheduler import Scheduler
from .store import PostgresStore
from .task import ScheduledTask
from .task_file import TaskSpec, load_tasks


def _build_task(
    spec: TaskSpec,
    settings: Settings,
    prompts: PromptRegistry,
    skills: SkillRegistry,
) -> ScheduledTask:
    """Turn one task from the file into a task the scheduler runs.

    Args:
        spec: The task from the file.
        settings: Application settings.
        prompts: Where the agent's prompts are read from.
        skills: The shared skill catalog. Each run gets its own fork.

    Returns:
        The task.
    """
    user_id = spec.user_id or settings.memory_default_user_id
    return ScheduledTask(
        id=spec.id,
        trigger=spec.build_trigger(),
        prompt=spec.prompt,
        build_agent=partial(build_scheduled_agent, settings, prompts, skills, user_id),
        channel=spec.build_channel(settings),
        policy=spec.build_policy(),
        user_id=user_id,
    )


def main() -> None:
    """Load the tasks and run them until Ctrl-C.

    Raises:
        SystemExit: The task file is missing or invalid.
    """
    settings = Settings()
    logging.basicConfig(level=settings.scheduler_log_level)
    path = settings.scheduler_tasks_path
    try:
        specs = load_tasks(path)
    except (OSError, ValueError) as error:
        raise SystemExit(f"Cannot load {path}: {error}") from error

    setup_tracing(settings)
    prompts = PromptRegistry(settings.prompts_dir)
    skills = SkillRegistry(settings)
    tasks = tuple(_build_task(spec, settings, prompts, skills) for spec in specs)
    Scheduler(settings, PostgresStore(settings), tasks).run_forever()


if __name__ == "__main__":
    main()

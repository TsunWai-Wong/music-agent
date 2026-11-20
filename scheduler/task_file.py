"""Load scheduled tasks from a TOML file. See docs/scheduler.md."""

import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_core import ErrorDetails

from src.config import NonBlankStr, Settings

from .delivery import (
    Channel,
    ConsoleChannel,
    ResendChannel,
    TelegramChannel,
    WebhookChannel,
)
from .notify_gate import Notify
from .trigger import CronExpr, CronTrigger, TimeZone

ChannelName = Literal["console", "webhook", "telegram", "resend"]


class TaskSpec(BaseModel):
    """One task as written in the task file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: NonBlankStr
    cron: CronExpr
    tz: TimeZone
    prompt: NonBlankStr
    notify: Notify
    channels: Annotated[list[ChannelName], Field(min_length=1)]
    user_id: NonBlankStr | None = None

    def build_trigger(self) -> CronTrigger:
        """Return when the task fires.

        Returns:
            The cron trigger.
        """
        return CronTrigger(expr=self.cron, tz=self.tz)

    def build_channels(self, settings: Settings) -> tuple[Channel, ...]:
        """Return where messages go.

        Args:
            settings: Application settings. Channels read their .env values here.

        Returns:
            One channel per name, in file order.

        Raises:
            ValueError: A channel's .env values are not set.
        """
        return tuple(_build_channel(name, settings) for name in self.channels)


def _build_channel(name: ChannelName, settings: Settings) -> Channel:
    """Build one channel from its name in the task file.

    Args:
        name: The channel's name.
        settings: Application settings.

    Returns:
        The channel.

    Raises:
        ValueError: The channel's .env values are not set.
    """
    if name == "webhook":
        return WebhookChannel(settings)
    if name == "telegram":
        return TelegramChannel(settings)
    if name == "resend":
        return ResendChannel(settings)
    return ConsoleChannel()


def load_tasks(path: Path) -> list[TaskSpec]:
    """Read and check every task in a task file.

    Args:
        path: The TOML file, with one [[tasks]] table per task.

    Returns:
        The tasks, in file order.

    Raises:
        OSError: The file can't be read.
        ValueError: The file or a task in it is invalid. For a task, the
            message names the task and the field.
    """
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"not valid TOML: {error}") from error

    if unknown := sorted(set(data) - {"tasks"}):
        raise ValueError(
            f"unknown keys {unknown}. Each task goes in a [[tasks]] table."
        )
    raw_tasks = data.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise ValueError("no [[tasks]] tables")

    specs = [
        _validate_task(raw, number) for number, raw in enumerate(raw_tasks, start=1)
    ]
    seen: set[str] = set()
    for spec in specs:
        if spec.id in seen:
            raise ValueError(f"task {spec.id!r}: the id is used more than once")
        seen.add(spec.id)
    return specs


def _validate_task(raw: object, number: int) -> TaskSpec:
    """Check one task table.

    Args:
        raw: The table as read from TOML.
        number: Its position in the file, from 1.

    Returns:
        The task.

    Raises:
        ValueError: The task is invalid. The message names it and the field.
    """
    try:
        return TaskSpec.model_validate(raw)
    except ValidationError as error:
        problems = "; ".join(_describe_error(detail) for detail in error.errors())
        raise ValueError(f"task {_name_task(raw, number)}: {problems}") from error


def _name_task(raw: object, number: int) -> str:
    """Name a task for an error message.

    Args:
        raw: The table as read from TOML.
        number: Its position in the file, from 1.

    Returns:
        The quoted id, or the position when there is no usable id.
    """
    task_id = raw.get("id") if isinstance(raw, dict) else None
    return repr(task_id) if isinstance(task_id, str) and task_id else f"#{number}"


def _describe_error(detail: ErrorDetails) -> str:
    """Turn one validation error into a short line.

    Args:
        detail: One error from a ValidationError.

    Returns:
        The field and what is wrong with it.
    """
    field = ".".join(str(part) for part in detail["loc"])
    return f"field {field!r}: {detail['msg']}" if field else detail["msg"]

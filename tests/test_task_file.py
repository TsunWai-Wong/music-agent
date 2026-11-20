"""Tests for the scheduler's task file loader, and the runs it builds."""

import json
from pathlib import Path
from typing import cast

import pytest

from agent.prompts import PromptRegistry
from agent.skills import SkillRegistry
from scheduler import ConsoleChannel, PostgresStore, SentMessage, load_tasks
from scheduler.__main__ import _build_task
from src.config import Settings
from tests.fakes import FakeStore

TaskTable = dict[str, str | list[str]]


class _FixedRater:
    """Gives every answer the same novelty score."""

    def rate_novelty(self, answer: str, recent: list[SentMessage]) -> float:
        """Return a fixed score.

        Args:
            answer: The run's answer. Ignored.
            recent: Earlier messages. Ignored.

        Returns:
            Always 1.
        """
        return 1.0


def _make_table(**changes: str | list[str] | None) -> TaskTable:
    """Return a valid task, with some fields changed.

    Args:
        **changes: Fields to set. None removes the field.

    Returns:
        The task table.
    """
    table: dict[str, str | list[str] | None] = {
        "id": "chart",
        "cron": "0 8 * * *",
        "tz": "UTC",
        "prompt": "List the chart.",
        "notify": "always",
        "channels": ["console"],
    }
    table.update(changes)
    return {key: value for key, value in table.items() if value is not None}


def _write_tasks(tmp_path: Path, *tables: TaskTable) -> Path:
    """Write a task file with one [[tasks]] table per task.

    Args:
        tmp_path: The folder to write in.
        *tables: The tasks.

    Returns:
        The file's path.
    """
    lines: list[str] = []
    for table in tables:
        lines.append("[[tasks]]")
        lines.extend(f"{key} = {json.dumps(value)}" for key, value in table.items())
    path = tmp_path / "tasks.toml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_committed_file_loads() -> None:
    """The committed task file holds one console task that always sends."""
    specs = load_tasks(Settings().scheduler_tasks_path)

    assert len(specs) == 1
    assert specs[0].notify == "always"
    assert specs[0].channels == ["console"]


def test_task_loads(tmp_path: Path) -> None:
    """A task keeps its prompt and notify rule, and prints."""
    [spec] = load_tasks(_write_tasks(tmp_path, _make_table(notify="when_new")))

    assert spec.prompt == "List the chart."
    assert spec.notify == "when_new"
    [channel] = spec.build_channels(Settings())
    assert isinstance(channel, ConsoleChannel)


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"cron": "0 8 * *"}, "cron"),
        ({"tz": "Mars/Base"}, "tz"),
        ({"channels": ["email"]}, "channels.0"),
        ({"channels": []}, "channels"),
        ({"channels": "console"}, "channels"),
        ({"notify": "sometimes"}, "notify"),
        ({"notify": None}, "notify"),
        ({"prompt": None}, "prompt"),
        ({"cronn": "0 8 * * *"}, "cronn"),
        ({"mode": "digest"}, "mode"),
    ],
)
def test_bad_field_names_task_and_field(
    tmp_path: Path, changes: dict[str, str | list[str] | None], field: str
) -> None:
    """A bad field stops the load with the task and the field named.

    Args:
        tmp_path: Where the task file is written.
        changes: Fields that make the task invalid.
        field: The field the error must name.
    """
    path = _write_tasks(tmp_path, _make_table(**changes))

    with pytest.raises(ValueError, match=rf"task 'chart': .*field '{field}'"):
        load_tasks(path)


def test_task_without_id_is_named_by_position(tmp_path: Path) -> None:
    """A task with no id is named by its place in the file."""
    path = _write_tasks(tmp_path, _make_table(), _make_table(id=None))

    with pytest.raises(ValueError, match=r"task #2: .*field 'id'"):
        load_tasks(path)


def test_duplicate_ids_fail(tmp_path: Path) -> None:
    """Two tasks with the same id are rejected."""
    path = _write_tasks(tmp_path, _make_table(), _make_table())

    with pytest.raises(ValueError, match="task 'chart': the id is used"):
        load_tasks(path)


def test_file_without_tasks_fails(tmp_path: Path) -> None:
    """A file with no [[tasks]] tables is rejected."""
    path = _write_tasks(tmp_path)

    with pytest.raises(ValueError, match=r"no \[\[tasks\]\] tables"):
        load_tasks(path)


def test_misspelled_table_fails(tmp_path: Path) -> None:
    """A [[task]] table is rejected, not skipped."""
    path = tmp_path / "tasks.toml"
    path.write_text('[[task]]\nid = "chart"\n', encoding="utf-8")

    with pytest.raises(ValueError, match="unknown keys"):
        load_tasks(path)


def test_each_run_gets_monitor_tools_and_gate(tmp_path: Path) -> None:
    """A run's agent has the monitor tools, fetch_webpage and the notify gate."""
    settings = Settings()
    [spec] = load_tasks(_write_tasks(tmp_path, _make_table()))
    task = _build_task(
        spec,
        settings,
        PromptRegistry(settings.prompts_dir),
        SkillRegistry(settings),
        _FixedRater(),
    )

    store = cast(PostgresStore, FakeStore())

    run = task.build_run(store, [])
    other = task.build_run(store, [])

    names = {schema.name for schema in run.agent.tools.get_schemas()}
    assert {"monitor_tool", "monitor_webpage", "fetch_webpage"} <= names
    assert "NotifyGate" in run.agent.middleware.describe_stack()
    assert run.monitor is not other.monitor
    assert (task.prompt, task.user_id) == (
        "List the chart.",
        settings.memory_default_user_id,
    )

"""Tests for the scheduler's task file loader."""

import json
from datetime import timedelta
from pathlib import Path

import pytest

from scheduler import (
    ConsoleChannel,
    DeliverAlways,
    DeliverOnTransition,
    load_tasks,
)
from src.config import Settings

TaskTable = dict[str, str | float]


def _make_table(**changes: str | float | None) -> TaskTable:
    """Return a valid digest task, with some fields changed.

    Args:
        **changes: Fields to set. None removes the field.

    Returns:
        The task table.
    """
    table: dict[str, str | float | None] = {
        "id": "chart",
        "cron": "0 8 * * *",
        "tz": "UTC",
        "prompt": "List the chart.",
        "mode": "digest",
        "channel": "console",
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
    """The committed task file holds one console digest."""
    specs = load_tasks(Settings().scheduler_tasks_path)

    assert len(specs) == 1
    assert specs[0].mode == "digest"
    assert specs[0].channel == "console"


def test_digest_sends_every_run(tmp_path: Path) -> None:
    """A digest gets DeliverAlways and prints to the console."""
    [spec] = load_tasks(_write_tasks(tmp_path, _make_table()))

    assert spec.build_policy() == DeliverAlways()
    assert isinstance(spec.build_channel(Settings()), ConsoleChannel)


def test_monitor_without_renotify_has_no_reminders(tmp_path: Path) -> None:
    """A monitor without renotify_hours never sends a reminder."""
    [spec] = load_tasks(_write_tasks(tmp_path, _make_table(mode="monitor")))

    assert spec.build_policy() == DeliverOnTransition(
        renotify_after=None, notify_recovery=True
    )


def test_monitor_renotify_hours_sets_reminders(tmp_path: Path) -> None:
    """renotify_hours becomes the gap between reminders."""
    table = _make_table(mode="monitor", renotify_hours=6)
    [spec] = load_tasks(_write_tasks(tmp_path, table))

    assert spec.build_policy() == DeliverOnTransition(
        renotify_after=timedelta(hours=6), notify_recovery=True
    )


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"cron": "0 8 * *"}, "cron"),
        ({"tz": "Mars/Base"}, "tz"),
        ({"mode": "weekly"}, "mode"),
        ({"channel": "email"}, "channel"),
        ({"renotify_hours": 6}, "renotify_hours"),
        ({"renotify_hours": 0, "mode": "monitor"}, "renotify_hours"),
        ({"prompt": None}, "prompt"),
        ({"cronn": "0 8 * * *"}, "cronn"),
    ],
)
def test_bad_field_names_task_and_field(
    tmp_path: Path, changes: dict[str, str | float | None], field: str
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

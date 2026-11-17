"""Tests for running skill scripts with SkillScriptRunner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.skill_scripts import SkillScriptRunner
from agent.skills import SkillRegistry
from src.config import Settings

_SKILL_DOC = "---\nname: demo\ndescription: A test skill.\n---\nRun the scripts.\n"


@pytest.fixture
def runner(tmp_path: Path) -> SkillScriptRunner:
    """Build a runner for a temp skill named demo, already loaded."""
    scripts_dir = tmp_path / "skills" / "demo" / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir.parent / "SKILL.md").write_text(_SKILL_DOC)
    (scripts_dir / "hello.sh").write_text('echo "hello $1"\n')
    (scripts_dir / "fail.sh").write_text("exit 3\n")
    (scripts_dir / "hello.py").write_text("import sys\nprint('hello', sys.argv[1])\n")
    (scripts_dir / "notes.txt").write_text("not a script\n")

    settings = Settings().model_copy(
        update={
            "skills_dir": tmp_path / "skills",
            "skill_output_dir": tmp_path / "outputs",
        }
    )
    registry = SkillRegistry(settings)
    registry.load_skill("demo")
    return SkillScriptRunner(settings, registry, tmp_path / ".env")


def test_shell_script_runs(runner: SkillScriptRunner) -> None:
    """A .sh script runs with bash and its stdout is saved."""
    result = json.loads(runner.run_skill_script("demo", "hello.sh", ["world"]))

    assert result["exit_code"] == 0
    assert result["stdout_head"] == "hello world\n"
    assert result["output_id"]


def test_shell_script_exit_code(runner: SkillScriptRunner) -> None:
    """A failed .sh script returns its exit code and no output_id."""
    result = json.loads(runner.run_skill_script("demo", "fail.sh"))

    assert result["exit_code"] == 3
    assert result["output_id"] is None


def test_python_script_runs(runner: SkillScriptRunner) -> None:
    """A .py script still runs with uv."""
    result = json.loads(runner.run_skill_script("demo", "hello.py", ["world"]))

    assert result["exit_code"] == 0
    assert result["stdout_head"] == "hello world\n"


def test_other_suffix_refused(runner: SkillScriptRunner) -> None:
    """A script with an unknown suffix is refused."""
    with pytest.raises(ValueError, match="suffix '.txt'"):
        runner.run_skill_script("demo", "notes.txt")

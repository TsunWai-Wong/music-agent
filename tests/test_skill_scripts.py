"""Tests for running skill scripts with SkillScriptRunner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.skill_scripts import HostScriptBackend, SkillScriptRunner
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
    return SkillScriptRunner(
        settings, registry, HostScriptBackend(settings), tmp_path / ".env"
    )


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


class _EnvRecorder:
    """A backend that records the env and network it gets and runs nothing."""

    def __init__(self) -> None:
        """Start with nothing recorded."""
        self.env: dict[str, str] | None = None
        self.network: bool | None = None

    def run_script(
        self, path: Path, args: list[str], env: dict[str, str], network: bool
    ) -> tuple[int, str, str]:
        """Record env and network, and report success."""
        self.env = env
        self.network = network
        return 0, "", ""


def test_backend_gets_only_skill_env(runner: SkillScriptRunner) -> None:
    """The backend gets the skill's own vars, not PATH or HOME."""
    runner.env_file.write_text("DEMO_TOKEN=abc\nOTHER=x\n")
    runner.settings = runner.settings.model_copy(
        update={"skill_script_env": {"demo": ["DEMO_TOKEN"]}}
    )
    recorder = _EnvRecorder()
    runner.backend = recorder

    runner.run_skill_script("demo", "hello.sh")

    assert recorder.env == {"DEMO_TOKEN": "abc"}


@pytest.mark.parametrize(("listed", "network"), [([], False), (["demo"], True)])
def test_network_only_for_listed_skills(
    runner: SkillScriptRunner, listed: list[str], network: bool
) -> None:
    """Only skills in skill_script_network get network."""
    runner.settings = runner.settings.model_copy(
        update={"skill_script_network": listed}
    )
    recorder = _EnvRecorder()
    runner.backend = recorder

    runner.run_skill_script("demo", "hello.sh")

    assert recorder.network is network

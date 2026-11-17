"""Tests for running skill scripts with SkillScriptRunner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.skill_scripts import HostScriptBackend, SkillScriptRunner, resolve_output
from agent.skills import SkillRegistry
from src.config import Settings

_SKILL_DOC = "---\nname: demo\ndescription: A test skill.\n---\nRun the scripts.\n"
_BAD_USER_IDS = ["", "../bob", "a/b", "a.b", "a b", "bob\n", "ü"]


@pytest.fixture
def runner(tmp_path: Path) -> SkillScriptRunner:
    """Build alice's runner for a temp skill named demo, already loaded."""
    scripts_dir = tmp_path / "skills" / "demo" / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir.parent / "SKILL.md").write_text(_SKILL_DOC)
    (scripts_dir / "hello.sh").write_text('echo "hello $1"\n')
    (scripts_dir / "fail.sh").write_text("exit 3\n")
    (scripts_dir / "hello.py").write_text("import sys\nprint('hello', sys.argv[1])\n")
    (scripts_dir / "notes.txt").write_text("not a script\n")
    (tmp_path / "users").mkdir()

    settings = Settings().model_copy(
        update={
            "skills_dir": tmp_path / "skills",
            "skill_output_dir": tmp_path / "outputs",
            "user_env_dir": tmp_path / "users",
            "skill_script_env": {"demo": ["DEMO_TOKEN"]},
        }
    )
    registry = SkillRegistry(settings)
    registry.load_skill("demo")
    return SkillScriptRunner(
        settings, registry, HostScriptBackend(settings), tmp_path / ".env", "alice"
    )


def _make_runner(runner: SkillScriptRunner, user_id: str) -> SkillScriptRunner:
    """Return a runner like the given one, for another user."""
    return SkillScriptRunner(
        runner.settings, runner.skills, runner.backend, runner.env_file, user_id
    )


def _write_user_env(runner: SkillScriptRunner, user_id: str, text: str) -> Path:
    """Write a user's env file with mode 0600 and return its path."""
    path = runner.settings.user_env_dir / f"{user_id}.env"
    path.write_text(text)
    path.chmod(0o600)
    return path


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
    recorder = _EnvRecorder()
    runner.backend = recorder

    runner.run_skill_script("demo", "hello.sh")

    assert recorder.env == {"DEMO_TOKEN": "abc"}


def test_user_env_wins(runner: SkillScriptRunner) -> None:
    """A value in the user's env file wins over .env."""
    runner.env_file.write_text("DEMO_TOKEN=shared\n")
    _write_user_env(runner, "alice", "DEMO_TOKEN=alice\n")
    recorder = _EnvRecorder()
    runner.backend = recorder

    runner.run_skill_script("demo", "hello.sh")

    assert recorder.env == {"DEMO_TOKEN": "alice"}


def test_no_other_user_token(runner: SkillScriptRunner) -> None:
    """Alice's script never gets the token in bob's env file."""
    _write_user_env(runner, "bob", "DEMO_TOKEN=bob\n")
    recorder = _EnvRecorder()
    runner.backend = recorder

    runner.run_skill_script("demo", "hello.sh")

    assert recorder.env == {}


def test_open_user_env_refused(runner: SkillScriptRunner) -> None:
    """A user env file that others may read is refused."""
    _write_user_env(runner, "alice", "DEMO_TOKEN=alice\n").chmod(0o644)

    with pytest.raises(ValueError, match="chmod 600"):
        runner.run_skill_script("demo", "hello.sh")


def test_output_saved_per_user(runner: SkillScriptRunner) -> None:
    """Stdout is saved in the user's own output folder."""
    result = json.loads(runner.run_skill_script("demo", "hello.sh", ["world"]))

    path = runner.settings.skill_output_dir / "alice" / f"{result['output_id']}.txt"
    assert path.read_text() == "hello world\n"


def test_no_other_user_output(runner: SkillScriptRunner) -> None:
    """Bob's output_id finds nothing for alice."""
    bob = _make_runner(runner, "bob")
    output_id = json.loads(bob.run_skill_script("demo", "hello.sh"))["output_id"]
    output_dir = runner.settings.skill_output_dir

    assert resolve_output(output_dir, "bob", output_id).is_file()
    assert not resolve_output(output_dir, "alice", output_id).exists()


@pytest.mark.parametrize("user_id", _BAD_USER_IDS)
def test_bad_user_id_refused(runner: SkillScriptRunner, user_id: str) -> None:
    """A user_id that is not letters, digits, '-' or '_' is refused."""
    with pytest.raises(ValueError, match="Bad user_id"):
        _make_runner(runner, user_id)
    with pytest.raises(ValueError, match="Bad user_id"):
        resolve_output(runner.settings.skill_output_dir, user_id, "x")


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

"""Run a loaded skill's scripts through a backend: the host or a sandbox."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from dotenv import dotenv_values

if TYPE_CHECKING:
    from src.config import Settings

    from .skills import SkillRegistry


def resolve_output(output_dir: Path, output_id: str) -> Path:
    """Return the file that holds a script's saved stdout.

    Args:
        output_dir: The folder that script outputs are saved in.
        output_id: The id that run_skill_script returned.

    Returns:
        The file's path. The file may not exist.

    Raises:
        ValueError: The id points outside the output folder.
    """
    output_dir = output_dir.resolve()
    path = (output_dir / f"{output_id}.txt").resolve()
    if path.parent != output_dir:
        raise ValueError(f"Bad output_id '{output_id}'.")
    return path


def pick_command(commands: dict[str, list[str]], path: Path) -> list[str]:
    """Return the command that runs a script with this file suffix.

    Args:
        commands: The command for each allowed suffix.
        path: The script file.

    Returns:
        The command, without the script and its arguments.

    Raises:
        ValueError: No command is set for the suffix.
    """
    command = commands.get(path.suffix)
    if command is None:
        allowed = ", ".join(sorted(commands))
        raise ValueError(
            f"Script '{path.name}' has suffix '{path.suffix}'. Allowed: {allowed}."
        )
    return command


class ScriptBackend(Protocol):
    """Somewhere a skill script can run."""

    def run_script(
        self, path: Path, args: list[str], env: dict[str, str], network: bool
    ) -> tuple[int, str, str]:
        """Run the script.

        Args:
            path: The script file.
            args: Command-line arguments for the script.
            env: The skill's env vars.
            network: Whether the script may reach the internet.

        Returns:
            The exit code, stdout and stderr. The exit code is -1 if the
            script timed out or could not start.
        """
        ...


class HostScriptBackend:
    """Run skill scripts as processes on the host."""

    def __init__(self, settings: Settings) -> None:
        """Set up the backend.

        Args:
            settings: Application settings.
        """
        self.settings = settings

    def run_script(
        self, path: Path, args: list[str], env: dict[str, str], network: bool
    ) -> tuple[int, str, str]:
        """Run the script with the skill's env plus skill_script_base_env.

        Args:
            path: The script file.
            args: Command-line arguments for the script.
            env: The skill's env vars.
            network: Ignored. Host scripts always have network.

        Returns:
            The exit code, stdout and stderr. The exit code is -1 on a timeout.
        """
        command = [
            *pick_command(self.settings.skill_script_commands, path),
            str(path),
            *args,
        ]
        base_env = {
            name: os.environ[name]
            for name in self.settings.skill_script_base_env
            if name in os.environ
        }
        timeout = self.settings.skill_script_timeout_seconds
        with subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**base_env, **env},
            start_new_session=True,
        ) as proc:
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                # Kill the whole group: uv's child Python outlives a plain kill.
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
                return -1, "", f"Script timed out after {timeout}s"
            return proc.returncode, stdout, stderr


class SkillScriptRunner:
    """Run scripts from `skills/<skill>/scripts/` with a filtered env."""

    def __init__(
        self,
        settings: Settings,
        skills: SkillRegistry,
        backend: ScriptBackend,
        env_file: Path,
    ) -> None:
        """Set up the runner.

        Args:
            settings: Application settings.
            skills: The registry that knows which skills are loaded.
            backend: Where the scripts run.
            env_file: The .env file that script env values are read from.
        """
        self.settings = settings
        self.skills = skills
        self.backend = backend
        self.env_file = env_file

    def run_skill_script(
        self, skill: str, script: str, args: list[str] | None = None
    ) -> str:
        """Run a script from a loaded skill, as its instructions say.

        The full stdout is saved and named by an output_id. Pass that id to
        the next tool instead of copying the output.

        Args:
            skill: Skill name. The skill must be loaded.
            script: File name in the skill's scripts folder, like "facts.py"
                or "setup.sh".
            args: Command-line arguments for the script.

        Returns:
            JSON with output_id (null if the script failed), exit_code,
            stderr_tail and stdout_head.
        """
        path = self._resolve_script(skill, script)
        # str(), since a small model may send numbers despite the schema.
        str_args = [str(arg) for arg in args or []]
        exit_code, stdout, stderr = self.backend.run_script(
            path,
            str_args,
            self._build_env(skill),
            network=skill in self.settings.skill_script_network,
        )
        max_chars = self.settings.skill_script_output_max_chars
        return json.dumps(
            {
                "output_id": self._save_output(stdout) if exit_code == 0 else None,
                "exit_code": exit_code,
                "stderr_tail": stderr[-max_chars:],
                "stdout_head": stdout[:max_chars],
            }
        )

    def _resolve_script(self, skill: str, script: str) -> Path:
        """Return the script's path, or refuse it.

        Raises:
            ValueError: The skill is not loaded, or the file is not directly
                in its scripts folder.
        """
        if not self.skills.is_loaded(skill):
            raise ValueError(f"Skill '{skill}' is not loaded. Call load_skill first.")
        scripts_dir = (self.skills.skills_dir / skill / "scripts").resolve()
        # resolve() also follows symlinks, so a link out of the folder fails.
        path = (scripts_dir / script).resolve()
        if path.parent != scripts_dir or not path.is_file():
            raise ValueError(f"No script '{script}' in skill '{skill}'.")
        return path

    def _build_env(self, skill: str) -> dict[str, str]:
        """Return the env vars listed for this skill, with values from .env.

        Read on every call, so a value added to .env needs no restart.
        """
        values = dotenv_values(self.env_file)
        env: dict[str, str] = {}
        for name in self.settings.skill_script_env.get(skill, []):
            value = values.get(name)
            if value:
                env[name] = value
        return env

    def _save_output(self, stdout: str) -> str:
        """Save stdout to the output folder and return its output_id."""
        output_dir = self.settings.skill_output_dir
        output_dir.mkdir(parents=True, exist_ok=True)
        output_id = uuid.uuid4().hex
        resolve_output(output_dir, output_id).write_text(stdout)
        return output_id

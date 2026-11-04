"""Run agent commands inside a restricted Docker container."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.config import Settings


class DockerSandbox:
    """Execute agent commands inside a restricted Docker container."""

    def __init__(self, settings: Settings, workspace: str | None = None) -> None:
        """Prepare the workspace.

        Args:
            settings: Application settings.
            workspace: The host folder to mount. None makes a temporary one.
        """
        self.settings = settings
        self.workspace = workspace or tempfile.mkdtemp(prefix="agent-")
        # If missing, Docker creates it as root and it is not writable.
        Path(self.workspace).mkdir(parents=True, exist_ok=True)

    def execute_command(self, command: str) -> str:
        """
        Execute a command in an isolated Docker sandbox.

        Args:
            command (str): Shell command to execute.

        Returns:
            str: JSON object with keys stdout, stderr and exit_code.
        """
        settings = self.settings
        docker_cmd = [
            "docker", "run",
            "--rm",
            "--user", settings.sandbox_user,
            "--memory", settings.sandbox_memory_limit,
            "--cpus", settings.sandbox_cpus,
            "--pids-limit", str(settings.sandbox_pids_limit),
            "--read-only",
            "--tmpfs", f"/tmp:size={settings.sandbox_tmpfs_size}",
            "--security-opt", "no-new-privileges",
            "--cap-drop", "ALL",
        ]

        # The only writable path that outlives a call.
        docker_cmd.extend([
            "-v", f"{self.workspace}:/workspace",
            "-w", "/workspace",
        ])

        if not settings.sandbox_network:
            docker_cmd.extend(["--network", "none"])

        docker_cmd.extend([settings.sandbox_image, "bash", "-c", command])

        try:
            result = subprocess.run(
                docker_cmd,
                capture_output=True,
                text=True,
                timeout=settings.sandbox_timeout_seconds,
            )
            return json.dumps({
                "stdout": result.stdout[-settings.sandbox_stdout_chars:],
                "stderr": result.stderr[-settings.sandbox_stderr_chars:],
                "exit_code": result.returncode,
            })
        except subprocess.TimeoutExpired:
            return json.dumps({
                "stdout": "",
                "stderr": (
                    f"Command timed out after {settings.sandbox_timeout_seconds}s"
                ),
                "exit_code": -1,
            })

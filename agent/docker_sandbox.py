"""Run scripts in a fresh, locked-down Docker container. See docs/sandbox.md."""

from __future__ import annotations

import io
import queue
import shlex
import subprocess
import tarfile
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from .skill_scripts import pick_command

if TYPE_CHECKING:
    from src.config import Settings


def _write_job(
    job: Path, files: dict[str, bytes], command: list[str], env: dict[str, str]
) -> None:
    """Write the job tar: the files plus a run.sh that runs the command.

    Every word in run.sh is quoted, so args and env values stay plain text.
    """
    words = ["exec", "env", *(f"{name}={value}" for name, value in env.items())]
    run_sh = shlex.join([*words, *command]) + "\n"
    with tarfile.open(job, "w") as tar:
        for name, data in {**files, "run.sh": run_sh.encode()}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def _read_result(result: Path) -> tuple[int, str, str]:
    """Return the exit code, stdout and stderr from a result tar."""
    texts: dict[str, str] = {}
    with tarfile.open(result) as tar:
        for name in ("exit_code", "stdout", "stderr"):
            member = tar.extractfile(name)
            if member is None:
                raise ValueError(f"'{name}' in the result tar is not a file.")
            texts[name] = member.read().decode(errors="replace")
    return int(texts["exit_code"]), texts["stdout"], texts["stderr"]


def _run_docker(args: list[str], check: bool) -> subprocess.CompletedProcess[str]:
    """Run a docker command and capture its output.

    Raises:
        subprocess.CalledProcessError: check is True and the command failed.
    """
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=check
    )


class DockerSandbox:
    """Run each job in its own container. Network goes only through the proxy."""

    def __init__(self, settings: Settings) -> None:
        """Set up the slots.

        Args:
            settings: Application settings.

        Raises:
            ValueError: SANDBOX_PROXY_URL has no host.
        """
        self.settings = settings
        proxy = urlparse(settings.sandbox_proxy_url).hostname
        if proxy is None:
            raise ValueError(
                f"SANDBOX_PROXY_URL '{settings.sandbox_proxy_url}' has no host."
            )
        # The URL's host is also the proxy's container name.
        self._proxy = proxy
        self._slots: queue.Queue[int] = queue.Queue()
        for slot in range(settings.sandbox_max_runs):
            self._slots.put(slot)

    def run_script(
        self, path: Path, args: list[str], env: dict[str, str], network: bool
    ) -> tuple[int, str, str]:
        """Run a skill script in a container.

        Args:
            path: The script file.
            args: Command-line arguments for the script.
            env: The skill's env vars. Nothing from the host is added.
            network: Whether the script may reach the internet through the
                proxy.

        Returns:
            The exit code, stdout and stderr. The exit code is -1 if the
            script timed out, no slot was free or the network failed.
        """
        command = [
            *pick_command(self.settings.sandbox_script_commands, path),
            path.name,
            *args,
        ]
        return self.run_job({path.name: path.read_bytes()}, command, env, network)

    def run_job(
        self,
        files: dict[str, bytes],
        command: list[str],
        env: dict[str, str],
        network: bool,
    ) -> tuple[int, str, str]:
        """Run a command next to the given files in a new container.

        Waits up to the timeout for a free slot.

        Args:
            files: File name to content. They sit in the command's folder.
            command: The command and its arguments.
            env: Env vars for the command.
            network: Whether the command may reach the internet through the
                proxy.

        Returns:
            The exit code, stdout and stderr. The exit code is -1 if the
            command timed out, no slot was free or the network failed.
        """
        timeout = self.settings.skill_script_timeout_seconds
        try:
            slot = self._slots.get(timeout=timeout)
        except queue.Empty:
            return -1, "", f"Sandbox busy: no free slot after {timeout}s"
        try:
            network_name = None
            if network:
                network_name = f"{self.settings.sandbox_network_prefix}-{slot}"
                try:
                    self._prepare_network(network_name)
                except subprocess.CalledProcessError as error:
                    return -1, "", f"Sandbox network failed: {error.stderr}"
            run_root = self.settings.sandbox_run_dir
            run_root.mkdir(parents=True, exist_ok=True)
            # mkdtemp makes the folder with mode 0700.
            with tempfile.TemporaryDirectory(dir=run_root) as tmp:
                run_dir = Path(tmp).resolve()
                _write_job(run_dir / "job.tar", files, command, env)
                proc = self._run_container(
                    run_dir, self.settings.sandbox_uid_base + slot, network_name
                )
                if proc is None:
                    return -1, "", f"Script timed out after {timeout}s"
                if proc.returncode != 0:
                    return proc.returncode, "", proc.stderr
                return _read_result(run_dir / "result.tar")
        finally:
            self._slots.put(slot)

    def _prepare_network(self, network: str) -> None:
        """Create the internal network if missing and join the proxy to it.

        Checked on every run, since a recreated proxy loses its networks.

        Raises:
            subprocess.CalledProcessError: A docker command failed, for
                example because the proxy is not running.
        """
        members = _run_docker(
            [
                "network",
                "inspect",
                "--format",
                "{{range .Containers}}{{.Name}} {{end}}",
                network,
            ],
            check=False,
        )
        if members.returncode != 0:
            _run_docker(["network", "create", "--internal", network], check=True)
        if self._proxy not in members.stdout.split():
            _run_docker(["network", "connect", network, self._proxy], check=True)

    def _run_container(
        self, run_dir: Path, uid: int, network: str | None
    ) -> subprocess.CompletedProcess[str] | None:
        """Run the job in run_dir and wait for it.

        Returns:
            The finished docker run, or None if it timed out.
        """
        name = f"sandbox-{uuid.uuid4().hex}"
        try:
            return subprocess.run(
                self._build_args(name, uid, run_dir, network),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=self.settings.skill_script_timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            # Killing the docker CLI leaves the container running. rm -f also
            # removes one that was created but never started.
            subprocess.run(
                ["docker", "rm", "-f", name], capture_output=True, check=False
            )
            return None

    def _build_args(
        self, name: str, uid: int, run_dir: Path, network: str | None
    ) -> list[str]:
        """Return the docker run command for one job.

        With no network the job gets --network none. Otherwise it joins that
        network and gets the proxy env vars.
        """
        settings = self.settings
        network_args = ["--network", "none"]
        if network is not None:
            url = settings.sandbox_proxy_url
            network_args = [
                "--network",
                network,
                "--env",
                f"HTTPS_PROXY={url}",
                "--env",
                f"HTTP_PROXY={url}",
            ]
        return [
            "docker",
            "run",
            "--rm",
            "--name",
            name,
            "--user",
            f"{uid}:{uid}",
            *network_args,
            "--read-only",
            "--tmpfs",
            f"/tmp:size={settings.sandbox_tmpfs_size}",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--memory",
            settings.sandbox_memory_limit,
            "--cpus",
            settings.sandbox_cpus,
            "--pids-limit",
            str(settings.sandbox_pids_limit),
            "--volume",
            f"{run_dir}:/job",
            settings.sandbox_image,
            "/job/job.tar",
            "/job/result.tar",
        ]

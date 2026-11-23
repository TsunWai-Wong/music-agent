"""Tests for running scripts with DockerSandbox."""

from __future__ import annotations

import io
import shlex
import stat
import subprocess
import tarfile
import time
from pathlib import Path

import pytest

from agent.docker_sandbox import DockerSandbox, _read_result, _write_job
from src.config import Settings


def _sandbox(tmp_path: Path, settings: Settings, **update: int) -> DockerSandbox:
    """Build a sandbox whose run folders go in tmp_path/runs."""
    return DockerSandbox(
        settings.model_copy(update={"sandbox_run_dir": tmp_path / "runs", **update})
    )


def _flag_value(args: list[str], flag: str) -> str:
    """Return the word after a flag."""
    return args[args.index(flag) + 1]


def _is_container_gone(image: str, wait_s: float) -> bool:
    """Return True once no container of the image is left, within wait_s."""
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        proc = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"ancestor={image}"],
            capture_output=True,
            text=True,
            check=True,
        )
        if not proc.stdout.strip():
            return True
        time.sleep(0.2)
    return False


def _flag_values(args: list[str], flag: str) -> list[str]:
    """Return the word after each use of a flag."""
    return [args[i + 1] for i, word in enumerate(args) if word == flag]


def test_build_args() -> None:
    """The container has no network, no caps, a read-only root and limits."""
    settings = Settings()
    args = DockerSandbox(settings)._build_args(
        "sandbox-x", 20003, Path("/runs/a"), None
    )

    assert args[:3] == ["docker", "run", "--rm"]
    assert _flag_value(args, "--name") == "sandbox-x"
    assert _flag_value(args, "--user") == "20003:20003"
    assert _flag_value(args, "--network") == "none"
    assert "--env" not in args
    assert "--read-only" in args
    assert _flag_value(args, "--cap-drop") == "ALL"
    assert _flag_value(args, "--security-opt") == "no-new-privileges"
    assert _flag_value(args, "--memory") == settings.sandbox_memory_limit
    assert _flag_value(args, "--cpus") == settings.sandbox_cpus
    assert _flag_value(args, "--pids-limit") == str(settings.sandbox_pids_limit)
    assert _flag_value(args, "--tmpfs") == f"/tmp:size={settings.sandbox_tmpfs_size}"
    assert _flag_value(args, "--volume") == "/runs/a:/job"
    assert args[-3:] == [settings.sandbox_image, "/job/job.tar", "/job/result.tar"]


def test_build_args_network() -> None:
    """A network job joins its network and gets the proxy env vars."""
    settings = Settings()
    args = DockerSandbox(settings)._build_args(
        "sandbox-x", 20003, Path("/runs/a"), "net-3"
    )
    url = settings.sandbox_proxy_url

    assert _flag_value(args, "--network") == "net-3"
    assert _flag_values(args, "--env") == [f"HTTPS_PROXY={url}", f"HTTP_PROXY={url}"]
    assert "--read-only" in args
    assert _flag_value(args, "--cap-drop") == "ALL"


def test_proxy_url_needs_host() -> None:
    """A proxy URL without a host is refused."""
    settings = Settings().model_copy(update={"sandbox_proxy_url": "proxy:3128"})

    with pytest.raises(ValueError, match="has no host"):
        DockerSandbox(settings)


@pytest.mark.parametrize(
    ("exists", "joined", "created", "connected"),
    [
        (False, False, True, True),
        (True, False, False, True),
        (True, True, False, False),
    ],
)
def test_prepare_network(
    monkeypatch: pytest.MonkeyPatch,
    exists: bool,
    joined: bool,
    created: bool,
    connected: bool,
) -> None:
    """A missing network is created, and the proxy joins it if it is not in."""
    sandbox = DockerSandbox(Settings())
    members = f"other {sandbox._proxy} " if joined else "other "
    calls: list[list[str]] = []

    def fake_docker(args: list[str], check: bool) -> subprocess.CompletedProcess[str]:
        """Record the call and answer like docker would."""
        calls.append(args)
        if args[1] == "inspect" and not exists:
            return subprocess.CompletedProcess(args, 1, "", "no such network")
        return subprocess.CompletedProcess(args, 0, members, "")

    monkeypatch.setattr("agent.docker_sandbox._run_docker", fake_docker)
    sandbox._prepare_network("net-0")

    assert (["network", "create", "--internal", "net-0"] in calls) == created
    assert (["network", "connect", "net-0", sandbox._proxy] in calls) == connected


def test_network_job_uses_slot_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A network job runs on its slot's network. Others get none."""
    sandbox = _sandbox(tmp_path, Settings())
    prepared: list[str] = []
    networks: list[str | None] = []

    def fake_run(
        run_dir: Path, uid: int, network: str | None
    ) -> subprocess.CompletedProcess[str]:
        """Record the network, then fail like docker would."""
        networks.append(network)
        return subprocess.CompletedProcess([], 125, "", "docker failed")

    monkeypatch.setattr(sandbox, "_prepare_network", prepared.append)
    monkeypatch.setattr(sandbox, "_run_container", fake_run)

    sandbox.run_job({}, ["true"], {}, network=True)
    sandbox.run_job({}, ["true"], {}, network=False)

    slot_network = f"{sandbox.settings.sandbox_network_prefix}-0"
    assert prepared == [slot_network]
    assert networks == [slot_network, None]


def test_network_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A docker network error is returned and the slot is freed."""
    sandbox = _sandbox(tmp_path, Settings(), sandbox_max_runs=1)

    def fail(network: str) -> None:
        """Fail like docker does when the proxy is not running."""
        raise subprocess.CalledProcessError(
            1, ["docker"], stderr="No such container: sandbox-proxy"
        )

    monkeypatch.setattr(sandbox, "_prepare_network", fail)

    assert sandbox.run_job({}, ["true"], {}, network=True) == (
        -1,
        "",
        "Sandbox network failed: No such container: sandbox-proxy",
    )
    assert sandbox._slots.qsize() == 1


def test_job_tar(tmp_path: Path) -> None:
    """The job tar holds the files and a run.sh that quotes every word."""
    job = tmp_path / "job.tar"
    command = ["python3", "hi.py", "a b", "$(id)"]

    _write_job(job, {"hi.py": b"print(1)\n"}, command, {"TOKEN": "x 'y'"})

    with tarfile.open(job) as tar:
        names = sorted(tar.getnames())
        run_sh_file = tar.extractfile("run.sh")
        assert run_sh_file is not None
        run_sh = run_sh_file.read().decode()
    assert names == ["hi.py", "run.sh"]
    assert shlex.split(run_sh) == ["exec", "env", "TOKEN=x 'y'", *command]


def test_read_result(tmp_path: Path) -> None:
    """The exit code, stdout and stderr come from the result tar."""
    result = tmp_path / "result.tar"
    with tarfile.open(result, "w") as tar:
        for name, text in {"exit_code": "3", "stdout": "out", "stderr": "err"}.items():
            info = tarfile.TarInfo(name)
            info.size = len(text)
            tar.addfile(info, io.BytesIO(text.encode()))

    assert _read_result(result) == (3, "out", "err")


def test_run_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each run gets a 0700 folder and the slot's uid. The folder is deleted."""
    sandbox = _sandbox(tmp_path, Settings())
    seen: dict[str, int] = {}

    def fake_run(
        run_dir: Path, uid: int, network: str | None
    ) -> subprocess.CompletedProcess[str]:
        """Record the folder mode and uid, then fail like docker would."""
        seen["mode"] = stat.S_IMODE(run_dir.stat().st_mode)
        seen["uid"] = uid
        return subprocess.CompletedProcess([], 125, "", "docker failed")

    monkeypatch.setattr(sandbox, "_run_container", fake_run)

    assert sandbox.run_job({}, ["true"], {}, network=False) == (
        125,
        "",
        "docker failed",
    )
    assert seen == {"mode": 0o700, "uid": sandbox.settings.sandbox_uid_base}
    assert list((tmp_path / "runs").iterdir()) == []


def test_busy_when_no_slot(tmp_path: Path) -> None:
    """A call fails with "busy" when every slot stays taken."""
    sandbox = _sandbox(
        tmp_path, Settings(), sandbox_max_runs=1, skill_script_timeout_seconds=1
    )
    sandbox._slots.get()

    exit_code, _, stderr = sandbox.run_job({}, ["true"], {}, network=False)

    assert exit_code == -1
    assert stderr.startswith("Sandbox busy")


def test_runs_shell_script(tmp_path: Path, docker_settings: Settings) -> None:
    """A .sh script gets its args and env as plain text. Its folder is deleted."""
    script = tmp_path / "hello.sh"
    script.write_text('printf "%s\\n" "$@" "$TOKEN"\necho oops >&2\nexit 3\n')
    sandbox = _sandbox(tmp_path, docker_settings)

    result = sandbox.run_script(script, ["a b", "$(id)"], {"TOKEN": "t"}, network=False)

    assert result == (3, "a b\n$(id)\nt\n", "oops\n")
    assert list((tmp_path / "runs").iterdir()) == []


def test_runs_python_script(tmp_path: Path, docker_settings: Settings) -> None:
    """A .py script runs with the image's Python and HOME inside /tmp."""
    script = tmp_path / "home.py"
    script.write_text("import os\nprint(os.environ['HOME'])\n")
    sandbox = _sandbox(tmp_path, docker_settings)

    exit_code, stdout, stderr = sandbox.run_script(script, [], {}, network=False)

    assert exit_code == 0, stderr
    assert stdout.startswith("/tmp/")


def test_timeout_kills_container(tmp_path: Path, docker_settings: Settings) -> None:
    """A slow script times out and its container is killed.

    A container takes about 2.5s to start, so the timeout is long enough for
    the script to be running when it fires.
    """
    script = tmp_path / "slow.sh"
    script.write_text("sleep 60\n")
    sandbox = _sandbox(tmp_path, docker_settings, skill_script_timeout_seconds=6)

    exit_code, _, stderr = sandbox.run_script(script, [], {}, network=False)

    assert exit_code == -1
    assert "timed out" in stderr
    assert _is_container_gone(docker_settings.sandbox_image, wait_s=5)

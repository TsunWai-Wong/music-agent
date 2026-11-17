"""Tests for the sandbox job-init script and image."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from src.config import Settings

_JOB_INIT = Path(__file__).resolve().parents[2] / "infra" / "sandbox" / "job-init"


def _make_job(job: Path, files: dict[str, str]) -> None:
    """Write a job tar that holds the given files."""
    with tarfile.open(job, "w") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def _read_result(result: Path) -> dict[str, str]:
    """Return each file in the result tar as text."""
    with tarfile.open(result) as tar:
        return {
            name: tar.extractfile(name).read().decode()
            for name in ("stdout", "stderr", "exit_code")
        }


def _run_init(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """Run job-init on the host with its temp folder inside tmp_path."""
    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()
    return subprocess.run(
        [sys.executable, str(_JOB_INIT), "job.tar", "result.tar"],
        cwd=tmp_path,
        env={**os.environ, "TMPDIR": str(tmp_dir)},
        capture_output=True,
        text=True,
        check=False,
    )


def _is_image_ready(image: str) -> bool:
    """Return True if Docker is running and the image is built."""
    try:
        proc = subprocess.run(
            ["docker", "image", "inspect", image], capture_output=True, check=False
        )
    except FileNotFoundError:
        return False
    return proc.returncode == 0


def test_runs_job(tmp_path: Path) -> None:
    """Init runs run.sh next to the job's files and saves its output."""
    _make_job(
        tmp_path / "job.tar",
        {"run.sh": "cat hello.txt\necho oops >&2\n", "hello.txt": "hello\n"},
    )

    proc = _run_init(tmp_path)

    assert proc.returncode == 0, proc.stderr
    assert _read_result(tmp_path / "result.tar") == {
        "stdout": "hello\n",
        "stderr": "oops\n",
        "exit_code": "0",
    }


def test_keeps_exit_code(tmp_path: Path) -> None:
    """A failed job still writes a result, and init exits 0."""
    _make_job(tmp_path / "job.tar", {"run.sh": "exit 3\n"})

    proc = _run_init(tmp_path)

    assert proc.returncode == 0, proc.stderr
    assert _read_result(tmp_path / "result.tar")["exit_code"] == "3"


def test_home_in_tmp(tmp_path: Path) -> None:
    """HOME points into the temp folder and is writable."""
    _make_job(tmp_path / "job.tar", {"run.sh": 'touch "$HOME/x" && echo "$HOME"\n'})

    _run_init(tmp_path)

    home = _read_result(tmp_path / "result.tar")["stdout"].strip()
    assert home.startswith(str(tmp_path / "tmp"))


def test_refuses_path_outside_job(tmp_path: Path) -> None:
    """A tar member outside the job folder fails init and writes nothing."""
    _make_job(tmp_path / "job.tar", {"run.sh": "true\n", "../../escape.txt": "x"})

    proc = _run_init(tmp_path)

    assert proc.returncode != 0
    assert not (tmp_path / "escape.txt").exists()
    assert not (tmp_path / "result.tar").exists()


def test_image_runs_job(tmp_path: Path) -> None:
    """The image imports httpx with no network and a read-only root."""
    settings = Settings()
    if not _is_image_ready(settings.sandbox_image):
        pytest.skip(f"Docker is not running or {settings.sandbox_image} is not built")
    _make_job(tmp_path / "job.tar", {"run.sh": 'python3 -c "import httpx"\n'})

    proc = subprocess.run(
        [
            "docker", "run", "--rm",
            "--network", "none",
            "--read-only",
            "--tmpfs", f"/tmp:size={settings.sandbox_tmpfs_size}",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "-v", f"{tmp_path}:/job",
            settings.sandbox_image, "/job/job.tar", "/job/result.tar",
        ],
        capture_output=True,
        text=True,
        timeout=settings.sandbox_timeout_seconds,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    result = _read_result(tmp_path / "result.tar")
    assert result["exit_code"] == "0", result["stderr"]

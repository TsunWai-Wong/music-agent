"""Tests that sandbox network goes only through the proxy.

They need Docker, the image, the running proxy and the internet.
"""

from __future__ import annotations

import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent.docker_sandbox import DockerSandbox
from src.config import Settings


@pytest.fixture
def sandbox(tmp_path: Path, proxy_settings: Settings) -> DockerSandbox:
    """Return a one-slot sandbox, so every job runs on slot 0."""
    return DockerSandbox(
        proxy_settings.model_copy(
            update={"sandbox_run_dir": tmp_path / "runs", "sandbox_max_runs": 1}
        )
    )


@pytest.fixture
def other_container_ip(proxy_settings: Settings) -> Iterator[str]:
    """Start a web server on slot 1's network and return its IP."""
    network = f"{proxy_settings.sandbox_network_prefix}-1"
    DockerSandbox(proxy_settings)._prepare_network(network)
    name = f"sandbox-test-{uuid.uuid4().hex}"
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            name,
            "--network",
            network,
            "--entrypoint",
            "python3",
            proxy_settings.sandbox_image,
            "-m",
            "http.server",
            "8000",
        ],
        capture_output=True,
        check=True,
    )
    try:
        yield subprocess.run(
            [
                "docker",
                "inspect",
                "--format",
                "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                name,
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


def _run_probe(
    sandbox: DockerSandbox, probes: list[tuple[str, str]], network: bool
) -> list[str]:
    """Run net_probe.py in the sandbox and return one result per probe."""
    script = Path(__file__).with_name("net_probe.py")
    args = [word for probe in probes for word in probe]
    exit_code, stdout, stderr = sandbox.run_script(script, args, {}, network)
    assert exit_code == 0, stderr
    return stdout.splitlines()


def test_reaches_internet(sandbox: DockerSandbox) -> None:
    """A network job reaches a public API through the proxy."""
    [status] = _run_probe(sandbox, [("get", "https://api.spotify.com/v1")], True)

    assert status.isdigit(), status


def test_no_direct_route(sandbox: DockerSandbox) -> None:
    """A network job can't reach the internet or the Mac without the proxy."""
    probes = [
        ("direct", "api.spotify.com:443"),
        ("direct", "host.docker.internal:5432"),
    ]

    results = _run_probe(sandbox, probes, True)

    assert all(result.startswith("fail") for result in results), results


def test_proxy_refuses(sandbox: DockerSandbox) -> None:
    """The proxy refuses the Mac, private addresses and ports other than 443."""
    probes = [
        ("proxy", "host.docker.internal:443"),
        ("proxy", "host.docker.internal:5432"),
        ("proxy", "127.0.0.1:443"),
        ("proxy", "10.0.0.1:443"),
        ("proxy", "169.254.169.254:443"),
        ("proxy", "api.spotify.com:22"),
        ("get", "http://169.254.169.254/"),
    ]

    results = _run_probe(sandbox, probes, True)

    assert all("403" in result for result in results), list(zip(probes, results))


def test_other_container_unreachable(
    sandbox: DockerSandbox, other_container_ip: str
) -> None:
    """A container on another slot's network can't be reached."""
    probes = [
        ("direct", f"{other_container_ip}:8000"),
        ("proxy", f"{other_container_ip}:443"),
    ]

    direct, proxy = _run_probe(sandbox, probes, True)

    assert direct.startswith("fail"), direct
    assert "403" in proxy, proxy


def test_no_network_without_flag(sandbox: DockerSandbox) -> None:
    """A job without network can't reach anything."""
    [result] = _run_probe(sandbox, [("get", "https://api.spotify.com/v1")], False)

    assert result.startswith("fail"), result

"""Shared fixtures for the sandbox tests."""

from __future__ import annotations

import subprocess
from urllib.parse import urlparse

import pytest

from src.config import Settings


def _is_image_ready(image: str) -> bool:
    """Return True if Docker is running and the image is built."""
    try:
        proc = subprocess.run(
            ["docker", "image", "inspect", image], capture_output=True, check=False
        )
    except FileNotFoundError:
        return False
    return proc.returncode == 0


@pytest.fixture
def docker_settings() -> Settings:
    """Return the settings, or skip when Docker or the image is missing."""
    settings = Settings()
    if not _is_image_ready(settings.sandbox_image):
        pytest.skip(f"Docker is not running or {settings.sandbox_image} is not built")
    return settings


def _is_running(container: str) -> bool:
    """Return True if the container is running."""
    proc = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.Running}}", container],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() == "true"


@pytest.fixture
def proxy_settings(docker_settings: Settings) -> Settings:
    """Return the settings, or skip when the proxy is not running."""
    proxy = urlparse(docker_settings.sandbox_proxy_url).hostname
    if proxy is None or not _is_running(proxy):
        pytest.skip("The proxy is not running. Start it: docker compose up -d proxy")
    return docker_settings

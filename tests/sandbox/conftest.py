"""Shared fixtures for the sandbox tests."""

from __future__ import annotations

import subprocess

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

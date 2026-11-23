"""Tests for PromptRegistry placeholders."""

from pathlib import Path

import pytest

from agent.prompts import PromptRegistry


def _write_prompt(prompts_dir: Path, text: str) -> PromptRegistry:
    """Write one prompt named demo and load the folder.

    Args:
        prompts_dir: Folder to write the prompt into.
        text: The prompt text.

    Returns:
        The registry.
    """
    (prompts_dir / "demo.md").write_text(text)
    return PromptRegistry(prompts_dir)


def test_fills_placeholders_and_keeps_dollar_signs(tmp_path: Path) -> None:
    """A {{placeholder}} is filled, and a $ is kept as text."""
    prompts = _write_prompt(tmp_path, "Today is {{today}}. Ke$ha tickets cost $50.")

    text = prompts.get_prompt("demo", today="2026-11-23")

    assert text == "Today is 2026-11-23. Ke$ha tickets cost $50."


def test_missing_value_raises(tmp_path: Path) -> None:
    """A placeholder with no value raises KeyError."""
    prompts = _write_prompt(tmp_path, "Today is {{today}}.")

    with pytest.raises(KeyError):
        prompts.get_prompt("demo")

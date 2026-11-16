"""Tests that the build-music-profile skill loads and fits its limit."""

from __future__ import annotations

from agent.skills import SkillRegistry
from src.config import Settings


def test_skill_loads_and_fits() -> None:
    """The skill is in the menu and SKILL.md is not cut when loaded."""
    settings = Settings()
    registry = SkillRegistry(settings)
    path = settings.skills_dir / "build-music-profile" / "SKILL.md"

    assert "build-music-profile:" in registry.get_menu()
    assert len(path.read_text()) <= settings.skill_doc_max_chars

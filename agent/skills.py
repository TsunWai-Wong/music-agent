"""Load skill documents from disk on demand."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from src.config import Settings

logger = logging.getLogger(__name__)


class Skill(BaseModel):
    """One skill directory, as read from disk.

    `doc` is the SKILL.md body, without the frontmatter.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    doc: str


def _read_frontmatter(doc: str) -> tuple[dict[str, object], str] | None:
    """Split a SKILL.md into its YAML frontmatter and its body.

    Args:
        doc: The full SKILL.md text.

    Returns:
        The frontmatter as a dict and the body, or None when the doc has
        no valid frontmatter.
    """
    lines = doc.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return None
    for end, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            try:
                meta = yaml.safe_load("".join(lines[1:end]))
            except yaml.YAMLError:
                return None
            if not isinstance(meta, dict):
                return None
            return meta, "".join(lines[end + 1 :]).lstrip()
    return None


class SkillRegistry:
    """Registry with on-demand skill loading."""

    def __init__(
        self, settings: Settings, catalog: dict[str, Skill] | None = None
    ) -> None:
        """Read the catalog from disk, unless one is given.

        Args:
            settings: Application settings.
            catalog: A catalog to reuse.
        """
        self.settings = settings
        self.skills_dir = settings.skills_dir
        self._catalog: dict[str, Skill] = {} if catalog is None else catalog
        self._active: dict[str, Skill] = {}
        if catalog is None:
            self._scan_skills()

    def fork_registry(self) -> SkillRegistry:
        """Return a registry for one session: same catalog, nothing loaded.

        Loaded skills must not leak into another session's instructions.
        """
        return SkillRegistry(self.settings, catalog=self._catalog)

    def _scan_skills(self) -> None:
        """Scan the skills directory and build the catalog.

        A skill is skipped with a warning when its SKILL.md has no valid
        frontmatter, its name differs from its folder, or it has no
        description.
        """
        if not self.skills_dir.is_dir():
            return

        # Sorted, so the model's menu is stable between runs.
        for skill_dir in sorted(self.skills_dir.iterdir()):
            if not skill_dir.is_dir():
                continue
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.exists():
                continue

            parsed = _read_frontmatter(skill_md.read_text())
            if parsed is None:
                logger.warning(
                    "Skill '%s' skipped: no valid frontmatter", skill_dir.name
                )
                continue
            meta, body = parsed
            name = meta.get("name")
            description = meta.get("description")
            if name != skill_dir.name:
                logger.warning(
                    "Skill '%s' skipped: name %r does not match its folder",
                    skill_dir.name,
                    name,
                )
                continue
            if not isinstance(description, str) or not description.strip():
                logger.warning("Skill '%s' skipped: no description", skill_dir.name)
                continue

            # One line, so each skill stays one line in the menu.
            self._catalog[skill_dir.name] = Skill(
                name=skill_dir.name,
                description=" ".join(description.split()),
                doc=body,
            )

    def get_menu(self) -> str:
        """Return the skill menu for the model. Empty when no skills exist."""
        return "\n".join(
            f"- {name}: {skill.description}"
            + (" [loaded]" if name in self._active else "")
            for name, skill in self._catalog.items()
        )

    def is_loaded(self, name: str) -> bool:
        """Say whether a skill is loaded in this registry."""
        return name in self._active

    def get_active_docs(self) -> str:
        """Return the full docs of every loaded skill.

        Lives in the instruction, not history, so compaction never removes it.
        """
        return "\n\n".join(
            f"## {name}\n{self._cap_doc(name, skill.doc)}"
            for name, skill in self._active.items()
        )

    def load_skill(self, name: str) -> str:
        """Activate a skill before answering a question it covers.

        The skill menu in your instructions lists only each skill's summary.
        Activating it adds its full instructions to your own instructions,
        where they stay until unloaded — so call this once and then follow them.

        Args:
            name: Skill name, exactly as it appears in the skill menu.
        """
        if name not in self._catalog:
            return f"Error: Unknown skill '{name}'. Check the skill menu."
        if name in self._active:
            return f"Skill '{name}' is already loaded."

        self._active[name] = self._catalog[name]
        return (
            f"Loaded skill '{name}'. Its full instructions are now in the "
            f"[Active skills] section of your instructions; follow them."
        )

    def unload_skill(self, name: str) -> str:
        """Unload a skill to free up context space.

        Args:
            name: Skill name, exactly as it appears in the skill menu.
        """
        if name not in self._active:
            return f"Skill '{name}' is not loaded."
        del self._active[name]
        return f"Unloaded skill '{name}'."

    def _cap_doc(self, name: str, doc: str) -> str:
        """Trim one skill doc and warn, since compaction cannot shrink it."""
        max_chars = self.settings.skill_doc_max_chars
        if len(doc) <= max_chars:
            return doc
        logger.warning(
            "Skill '%s' doc truncated: %d -> %d chars",
            name,
            len(doc),
            max_chars,
        )
        return doc[:max_chars] + "\n…[truncated]"

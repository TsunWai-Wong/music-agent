"""Load skill documents from disk on demand."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from .models import JsonObject

if TYPE_CHECKING:
    from src.config import Settings

logger = logging.getLogger(__name__)


class Skill(BaseModel):
    """One skill directory, as read from disk."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    doc: str
    # From the optional schema.json. Nothing registers these yet.
    tools: list[JsonObject] = Field(default_factory=list)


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
        """Scan the skills directory and build the catalog."""
        if not self.skills_dir.is_dir():
            return

        # Sorted, so the model's menu is stable between runs.
        for skill_dir in sorted(self.skills_dir.iterdir()):
            if not skill_dir.is_dir():
                continue
            skill_md = skill_dir / "SKILL.md"
            schema_file = skill_dir / "schema.json"
            if not skill_md.exists():
                continue

            doc = skill_md.read_text()
            first_heading = ""
            for line in doc.splitlines():
                if line.startswith("# "):
                    first_heading = line[2:].strip()
                    break

            schemas = []
            if schema_file.exists():
                schemas = json.loads(schema_file.read_text())

            self._catalog[skill_dir.name] = Skill(
                name=skill_dir.name,
                description=first_heading,
                doc=doc,
                tools=schemas,
            )

    def get_menu(self) -> str:
        """Return the skill menu for the model. Empty when no skills exist."""
        return "\n".join(
            f"- {name}: {skill.description}"
            + (" [loaded]" if name in self._active else "")
            for name, skill in self._catalog.items()
        )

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

"""Load prompts from a folder of Markdown files."""

import re
from pathlib import Path


class PromptRegistry:
    """Prompts read from disk, one Markdown file each."""

    def __init__(self, prompts_dir: Path) -> None:
        """Read every prompt in the folder.

        Args:
            prompts_dir: Folder of prompts. A file's name, without .md, is
                the prompt's name.

        Raises:
            FileNotFoundError: The folder does not exist.
        """
        if not prompts_dir.is_dir():
            raise FileNotFoundError(f"Prompt folder not found: {prompts_dir}")
        self._prompts = {
            path.stem: path.read_text().strip() for path in prompts_dir.glob("*.md")
        }

    def get_prompt(self, name: str, **values: str) -> str:
        """Return a prompt with its {{placeholders}} filled in.

        Args:
            name: Prompt name, the file name without .md.
            **values: A value for each {{placeholder}}.

        Returns:
            The prompt.

        Raises:
            KeyError: The prompt or one of its values is missing.
        """
        return re.sub(
            r"\{\{(\w+)\}\}", lambda match: values[match[1]], self._prompts[name]
        )

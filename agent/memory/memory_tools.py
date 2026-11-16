"""The tool that lists the facts skill scripts saved."""

from __future__ import annotations

import json
from collections import defaultdict

from .memory_store import UserMemoryStore


class MemoryTools:
    """List one user's facts. The user is never a tool argument."""

    def __init__(self, store: UserMemoryStore, user_id: str) -> None:
        """Set up the tools.

        Args:
            store: The memory store.
            user_id: Whose facts. The agent's user.
        """
        self.store = store
        self.user_id = user_id

    def list_facts(self, source: str) -> str:
        """List the saved facts from one source, grouped by type.

        Args:
            source: Where the facts come from, like "spotify".

        Returns:
            JSON that maps each memory type to its facts.
        """
        rows = self.store.list_active(self.user_id, source=source)
        groups: dict[str, list[str]] = defaultdict(list)
        for row in rows:
            groups[row["memory_type"]].append(row["content"])
        return json.dumps(groups)

"""Tools that read the user's memories."""

from __future__ import annotations

import json
from collections import defaultdict

from .memory_store import UserMemoryStore


class MemoryTools:
    """Read one user's memories. The user is never a tool argument."""

    def __init__(
        self,
        store: UserMemoryStore,
        user_id: str,
        search_limit: int,
        search_threshold: float,
    ) -> None:
        """Set up the tools.

        Args:
            store: The memory store.
            user_id: Whose memories. The agent's user.
            search_limit: Most memories one search returns.
            search_threshold: Lowest score a search returns.
        """
        self.store = store
        self.user_id = user_id
        self.search_limit = search_limit
        self.search_threshold = search_threshold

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

    def search_memory(self, query: str) -> str:
        """Search what you know about the user from earlier chats and their profile.

        Args:
            query: What to look for, like "home city" or "favourite genres".

        Returns:
            JSON list of the closest memories.
        """
        rows = self.store.search_memories(
            self.user_id, query, self.search_limit, self.search_threshold
        )
        return json.dumps([row["content"] for row in rows])

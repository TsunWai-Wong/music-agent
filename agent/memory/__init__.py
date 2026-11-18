"""User memory: an append-only store and a writer that feeds it.

Standing preferences are loaded at the start of each question. The model reads
other memories through MemoryTools. The writer saves chat memories after the
run, and the facts that skill scripts print.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..llm_service import LLMService
from ..prompts import PromptRegistry
from .database import Database
from .embedder import load_embedder
from .memory_store import UserMemoryStore
from .memory_tools import MemoryTools
from .memory_writer import MemoryWriter
from .types import (
    MemoryContent,
    MemoryContents,
    MemoryOperation,
    MemoryType,
)

if TYPE_CHECKING:
    from src.config import Settings

__all__ = [
    "Database",
    "MemoryContent",
    "MemoryContents",
    "MemoryOperation",
    "MemoryTools",
    "MemoryType",
    "MemoryWriter",
    "UserMemoryStore",
    "build_memory",
    "load_embedder",
]


def build_memory(
    settings: Settings,
    prompts: PromptRegistry,
    llm: LLMService | None = None,
    user_id: str | None = None,
) -> tuple[MemoryWriter, UserMemoryStore]:
    """Build the store and its writer.

    Register the writer as middleware, and give the store to the agent.

    Args:
        settings: Application settings.
        prompts: Where the writer's prompts are read from.
        llm: The model service. None builds one from settings.
        user_id: Whose memories. None uses the configured default.

    Returns:
        The writer and the store.

    Raises:
        ValueError: DATABASE_URL is not set.
    """
    if settings.database_url is None:
        raise ValueError("Memory needs DATABASE_URL in .env.")
    store = UserMemoryStore(
        settings,
        Database(settings.database_url.get_secret_value()),
        embedder=load_embedder(settings),
    )
    store.ensure_schema()
    writer = MemoryWriter(
        settings,
        store,
        llm or LLMService(settings),
        prompts,
        user_id or settings.memory_default_user_id,
    )
    return writer, store

"""Vocabulary of the memory store: types, verbs and confidence levels."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class MemoryType(StrEnum):
    """What a memory is.

    DIRECTIVE   how to respond           preference, constraint, instruction
    PROFILE     who the user is          fact, skill, relationship, interest
    CURRENT     what they are doing now  goal, project, situational context
    EVENT       what happened            a dated, historical occurrence
    """

    DIRECTIVE = "directive"
    PROFILE = "profile"
    CURRENT = "current"
    EVENT = "event"


class Operation(StrEnum):
    """What one row does to the log. Every one is an INSERT."""

    ADD = "add"
    UPDATE = "update"
    INVALIDATE = "invalidate"


# Confidence: how directly the user said it. Model floats all cluster.
STATED = 3
IMPLIED = 2
INFERRED = 1

# The source of memories learned in chat. Matches the default in schema.sql.
CHAT_SOURCE = "chat"


def compute_expiry(
    memory_type: MemoryType,
    confidence: int,
    ttl_days: Mapping[str, int],
    inferred_ttl_days: int,
    now: datetime | None = None,
) -> datetime | None:
    """Work out when a memory stops counting.

    Args:
        memory_type: The memory's type.
        confidence: The memory's confidence.
        ttl_days: Days to live per type. Types not listed never expire.
        inferred_ttl_days: The longest an inferred memory may live.
        now: The current time.

    Returns:
        The expiry time, or None if it never expires.
    """
    now = now or datetime.now(UTC)
    days = ttl_days.get(MemoryType(memory_type).value)
    if confidence <= INFERRED:
        days = inferred_ttl_days if days is None else min(days, inferred_ttl_days)
    return now + timedelta(days=days) if days else None


class MemoryContent(BaseModel):
    """One candidate memory, before anything has been looked up."""

    content: str = Field(min_length=1)
    memory_type: MemoryType
    confidence: int = Field(default=IMPLIED, ge=INFERRED, le=STATED)


class MemoryOperation(BaseModel):
    """What the writer decided to do with one MemoryContent.

    `noop` has no row on the log. It keeps junk out of the store.
    """

    verb: Literal["add", "update", "invalidate", "noop"]
    # Required for update and invalidate. Checked against the rows shown.
    target_id: int | None = None
    reason: str = ""


class MemoryContents(BaseModel):
    """What one extraction returns."""

    memories: list[MemoryContent] = Field(default_factory=list)

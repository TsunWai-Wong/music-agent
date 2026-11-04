"""Helpers every service shares."""

from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass, field

from src.core.errors import ProviderError
from src.core.schema import Item, ToolResult


@dataclass(frozen=True)
class Attempt[T]:
    """The outcome of one adapter call."""

    source: str
    items: Sequence[T] = field(default_factory=list)
    warning: str | None = None


def try_fetch[T](source: str, fetch: Callable[[], Sequence[T]]) -> Attempt[T]:
    """Run an adapter call, turning a provider failure into a warning.

    Args:
        source: The API being called.
        fetch: The adapter call.

    Returns:
        The items, or the reason there are none.
    """
    try:
        return Attempt(source, fetch())
    except ProviderError as exc:
        return Attempt(source, warning=str(exc))


def build_result[T: Item](
    items: Iterable[T],
    attempts: Sequence[Attempt[Item]],
    empty_note: str | None = None,
) -> ToolResult[T]:
    """Build what a tool returns from the items and how the calls went.

    Args:
        items: The final items.
        attempts: Every adapter call that was made.
        empty_note: A hint for the model when the calls worked but found nothing.

    Returns:
        The result. `error` is set only if every call failed.
    """
    failures = list(dict.fromkeys(a.warning for a in attempts if a.warning))
    used = list(dict.fromkeys(a.source for a in attempts if not a.warning))
    if not used:
        return ToolResult(error="; ".join(failures))

    found = list(items)
    notes = [empty_note] if empty_note and not found else []
    return ToolResult(items=found, sources_used=used, warnings=[*failures, *notes])


def fetch_items[T: Item](
    source: str,
    fetch: Callable[[], Sequence[T]],
    empty_note: str | None = None,
) -> ToolResult[T]:
    """Build a result from one adapter call.

    Args:
        source: The API being called.
        fetch: The adapter call.
        empty_note: A hint for the model when the call found nothing.

    Returns:
        The result.
    """
    attempt = try_fetch(source, fetch)
    return build_result(attempt.items, [attempt], empty_note)


def pick_limit(limit: int | None, default: int, maximum: int) -> int:
    """Choose how many results to return.

    Args:
        limit: What the model asked for, if anything.
        default: The value when it asked for nothing.
        maximum: The largest value allowed.

    Returns:
        A number from 1 to `maximum`.
    """
    return max(1, min(limit or default, maximum))


def dedupe_items[T](items: Iterable[T], key: Callable[[T], Hashable]) -> list[T]:
    """Drop later items that have the same key as an earlier one.

    Args:
        items: The items, best first.
        key: Gives the value that makes two items the same.

    Returns:
        The items that remain, in order.
    """
    unique: dict[Hashable, T] = {}
    for item in items:
        unique.setdefault(key(item), item)
    return list(unique.values())

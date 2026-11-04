"""Errors raised by the music adapters."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager


class ProviderError(Exception):
    """A music API call failed. The message is safe to show the model."""

    def __init__(self, source: str, reason: str) -> None:
        """Build the error.

        Args:
            source: The API that failed, such as "brave".
            reason: A short reason. Must never contain a URL or a key.
        """
        super().__init__(f"{source} failed: {reason}")
        self.source = source
        self.reason = reason


@contextmanager
def guard_parsing(source: str) -> Iterator[None]:
    """Turn a malformed API response into a ProviderError.

    Args:
        source: The API whose response is being read.

    Yields:
        Nothing.

    Raises:
        ProviderError: The response did not have the expected shape.
    """
    try:
        yield
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise ProviderError(source, "unexpected response") from exc


def check_mbid(source: str, mbid: str) -> str:
    """Validate a MusicBrainz ID before it goes into a URL or a query.

    Args:
        source: The API about to use the ID.
        mbid: The ID to check.

    Returns:
        The ID in canonical form.

    Raises:
        ProviderError: The ID is not a UUID.
    """
    try:
        return str(uuid.UUID(mbid))
    except ValueError:
        raise ProviderError(source, "invalid mbid") from None

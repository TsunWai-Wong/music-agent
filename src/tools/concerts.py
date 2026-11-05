"""Tools that find concerts."""

from collections.abc import Callable

from src.services.events import EventService


def build_concert_tools(events: EventService) -> list[Callable[..., str]]:
    """Build the concert tools.

    Args:
        events: The service behind the tools.

    Returns:
        The tools.
    """

    def find_concerts(
        artist: str,
        country: str | None = None,
        city: str | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
        limit: int | None = None,
    ) -> str:
        """Find upcoming concerts of an artist. Coverage is mainly US and Europe.

        Args:
            artist: Artist name.
            country: Two-letter country code, such as US.
            city: City name.
            from_date: First day to include, as YYYY-MM-DD. Empty means today.
            to_date: Last day to include, as YYYY-MM-DD.
            limit: Maximum number of concerts.
        """
        return events.find_concerts(
            artist, country, city, from_date, to_date, limit
        ).model_dump_json()

    return [find_concerts]

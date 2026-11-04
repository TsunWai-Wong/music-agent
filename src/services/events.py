"""Find concerts."""

import datetime as dt

from src.adapters.ticketmaster import TicketmasterAdapter
from src.config import Settings
from src.core.schema import Event, ToolResult
from src.services.common import fetch_items, pick_limit


class EventService:
    """Answers questions about upcoming concerts."""

    def __init__(self, ticketmaster: TicketmasterAdapter, settings: Settings) -> None:
        """Set up the service.

        Args:
            ticketmaster: The concerts adapter.
            settings: The application settings.
        """
        self._ticketmaster = ticketmaster
        self._settings = settings

    def find_concerts(
        self,
        artist: str,
        country: str | None = None,
        city: str | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
        limit: int | None = None,
    ) -> ToolResult[Event]:
        """Find upcoming concerts of an artist.

        Args:
            artist: The artist name.
            country: A two-letter country code.
            city: A city name.
            from_date: First day to include, as YYYY-MM-DD. None means today.
            to_date: Last day to include, as YYYY-MM-DD.
            limit: The maximum number of concerts.

        Returns:
            The concerts, soonest first.
        """
        size = pick_limit(
            limit, self._settings.concerts_limit, self._settings.result_limit_max
        )
        start = from_date or dt.datetime.now(dt.UTC).date().isoformat()
        return fetch_items(
            self._ticketmaster.source,
            lambda: self._ticketmaster.find_concerts(
                artist, country, city, start, to_date, size
            ),
            empty_note="Ticketmaster is mainly US and Europe. Try web_search.",
        )

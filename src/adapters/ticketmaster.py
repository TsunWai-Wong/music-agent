"""Ticketmaster Discovery API: find concerts."""

from src.core.cache import Fetched
from src.core.errors import guard_parsing
from src.core.http import HttpClient
from src.core.schema import Event, JsonObject, parse_datetime


class TicketmasterAdapter:
    """Searches Ticketmaster music events."""

    def __init__(self, http: HttpClient, page_size: int) -> None:
        """Set up the adapter.

        Args:
            http: The client for the API.
            page_size: How many events to read before filtering by artist.
        """
        self.source = http.source
        self._http = http
        self._page_size = page_size

    def find_concerts(
        self,
        artist: str,
        country: str | None,
        city: str | None,
        from_date: str | None,
        to_date: str | None,
        limit: int,
    ) -> list[Event]:
        """Find concerts of an artist.

        Args:
            artist: The artist name.
            country: A two-letter country code.
            city: A city name.
            from_date: First day to include, as YYYY-MM-DD.
            to_date: Last day to include, as YYYY-MM-DD.
            limit: The maximum number of concerts.

        Returns:
            The artist's concerts with a known date, soonest first.
            Keyword search also finds tribute acts, so those are left out.

        Raises:
            ProviderError: The call failed.
        """
        fetched = self._http.get_json(
            "events.json",
            {
                "keyword": artist,
                "classificationName": "music",
                "countryCode": country,
                "city": city,
                "startDateTime": f"{from_date}T00:00:00Z" if from_date else None,
                "endDateTime": f"{to_date}T23:59:59Z" if to_date else None,
                "size": self._page_size,
                "sort": "date,asc",
            },
        )
        with guard_parsing(self._http.source):
            # The API leaves out _embedded when nothing matches.
            entries = (fetched.data.get("_embedded") or {}).get("events", [])
            events = [self._map_event(entry, artist, fetched) for entry in entries]
            return [event for event in events if event][:limit]

    def _map_event(
        self, entry: JsonObject, artist: str, fetched: Fetched
    ) -> Event | None:
        """Map one event. Gives None if it has no date or isn't by the artist."""
        dates = entry.get("dates") or {}
        day = parse_datetime((dates.get("start") or {}).get("localDate"))
        embedded = entry.get("_embedded") or {}
        performers = [item.get("name") for item in embedded.get("attractions") or []]
        wanted = artist.casefold()
        matched = next(
            (name for name in performers if name and name.casefold() == wanted),
            None,
        )
        if not day or not matched:
            return None
        venue: JsonObject = next(iter(embedded.get("venues") or []), {})
        return Event(
            source=self._http.source,
            url=entry["url"],
            fetched_at=fetched.fetched_at,
            name=entry["name"],
            artist=matched,
            venue=venue.get("name") or "",
            city=(venue.get("city") or {}).get("name") or "",
            country=(venue.get("country") or {}).get("countryCode") or "",
            date=day.date(),
            ticket_status=(dates.get("status") or {}).get("code"),
        )

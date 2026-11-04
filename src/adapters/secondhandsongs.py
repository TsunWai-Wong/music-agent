"""SecondHandSongs: find cover versions.

Uses title search only, because /work/{id} is behind a Cloudflare challenge.
So results can include different songs with the same title.
"""

from src.core.errors import guard_parsing
from src.core.http import HttpClient
from src.core.schema import Cover


class SecondHandSongsAdapter:
    """Searches SecondHandSongs performances."""

    def __init__(self, http: HttpClient) -> None:
        """Set up the adapter.

        Args:
            http: The client for the API.
        """
        self.source = http.source
        self._http = http

    def find_covers(self, title: str, artist: str | None, limit: int) -> list[Cover]:
        """Find performances of a title, leaving out originals.

        Args:
            title: The song title.
            artist: The original artist. Their own versions are left out.
            limit: The maximum number of covers.

        Returns:
            The covers, exact title matches first. The search response has
            no dates, so year is empty.

        Raises:
            ProviderError: The call failed.
        """
        fetched = self._http.get_json(
            "search/performance", {"title": title, "format": "json"}
        )
        original = artist.casefold() if artist else None
        covers: list[Cover] = []
        with guard_parsing(self._http.source):
            for entry in fetched.data["resultPage"]:
                performer = entry["performer"]["name"]
                if entry.get("isOriginal") or performer.casefold() == original:
                    continue
                covers.append(
                    Cover(
                        source=self._http.source,
                        url=entry["uri"],
                        fetched_at=fetched.fetched_at,
                        title=entry["title"],
                        artist=performer,
                    )
                )
        covers.sort(key=lambda cover: cover.title.casefold() != title.casefold())
        return covers[:limit]

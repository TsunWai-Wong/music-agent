"""iTunes Search API: song metadata and 30-second previews."""

import datetime as dt

from src.core.errors import guard_parsing
from src.core.http import HttpClient
from src.core.schema import ItunesTrack, JsonObject, parse_datetime


class ItunesAdapter:
    """Finds songs in the iTunes Store and downloads their previews."""

    def __init__(self, http: HttpClient, country: str) -> None:
        """Set up the adapter.

        Args:
            http: The client for the API.
            country: The two-letter code of the store to search.
        """
        self.source = http.source
        self._http = http
        self._country = country

    def search_songs(self, term: str, limit: int) -> list[ItunesTrack]:
        """Search songs by words such as the title and artist.

        Args:
            term: The words to search for.
            limit: The maximum number of songs.

        Returns:
            The songs, best match first.

        Raises:
            ProviderError: The call failed or the reply was malformed.
        """
        params = {
            "term": term,
            "media": "music",
            "entity": "song",
            "country": self._country,
            "limit": limit,
        }
        fetched = self._http.get_json("search", params)
        with guard_parsing(self.source):
            rows = fetched.data["results"][:limit]
            return [self._read_track(row, fetched.fetched_at) for row in rows]

    def download_preview(self, url: str) -> bytes:
        """Download a song's preview.

        Args:
            url: The song's preview_url.

        Returns:
            The audio file's bytes, usually AAC in an .m4a file.

        Raises:
            ProviderError: The download failed.
        """
        return self._http.get_bytes(url)

    def _read_track(self, row: JsonObject, fetched_at: dt.datetime) -> ItunesTrack:
        """Turn one search result into a track."""
        duration_ms = row.get("trackTimeMillis")
        released = parse_datetime(row.get("releaseDate"))
        return ItunesTrack(
            source=self.source,
            url=row["trackViewUrl"],
            fetched_at=fetched_at,
            title=row["trackName"],
            artist=row["artistName"],
            album=row.get("collectionName"),
            genre=row.get("primaryGenreName"),
            duration_s=round(duration_ms / 1000) if duration_ms else None,
            release_date=released.date() if released else None,
            artwork_url=row.get("artworkUrl100"),
            preview_url=row.get("previewUrl"),
        )

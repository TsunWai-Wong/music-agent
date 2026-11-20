"""iTunes Search API: songs, albums and 30-second previews."""

import datetime as dt

from src.core.cache import Fetched
from src.core.errors import guard_parsing
from src.core.http import HttpClient, ParamValue
from src.core.schema import ItunesAlbum, ItunesTrack, JsonObject, parse_datetime


class ItunesAdapter:
    """Finds songs and albums in the iTunes Store and downloads previews."""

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
        fetched = self._search(term, "song", limit)
        with guard_parsing(self.source):
            rows = fetched.data["results"][:limit]
            return [self._read_track(row, fetched.fetched_at) for row in rows]

    def search_albums(self, term: str, limit: int) -> list[ItunesAlbum]:
        """Search albums by words such as the title and artist.

        Args:
            term: The words to search for.
            limit: The maximum number of albums.

        Returns:
            The albums, best match first.

        Raises:
            ProviderError: The call failed or the reply was malformed.
        """
        fetched = self._search(term, "album", limit)
        with guard_parsing(self.source):
            rows = fetched.data["results"][:limit]
            return [self._read_album(row, fetched.fetched_at) for row in rows]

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

    def _search(self, term: str, entity: str, limit: int) -> Fetched:
        """Search the store for one kind of entry.

        Args:
            term: The words to search for.
            entity: The kind of entry, such as "song" or "album".
            limit: The maximum number of entries.

        Returns:
            The raw reply.

        Raises:
            ProviderError: The call failed.
        """
        params: dict[str, ParamValue] = {
            "term": term,
            "media": "music",
            "entity": entity,
            "country": self._country,
            "limit": limit,
        }
        return self._http.get_json("search", params)

    def _read_track(self, row: JsonObject, fetched_at: dt.datetime) -> ItunesTrack:
        """Turn one song search result into a track.

        Args:
            row: The search result.
            fetched_at: When the reply was fetched.

        Returns:
            The track.
        """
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

    def _read_album(self, row: JsonObject, fetched_at: dt.datetime) -> ItunesAlbum:
        """Turn one album search result into an album.

        Args:
            row: The search result.
            fetched_at: When the reply was fetched.

        Returns:
            The album.
        """
        return ItunesAlbum(
            source=self.source,
            url=row["collectionViewUrl"],
            fetched_at=fetched_at,
            title=row["collectionName"],
            artist=row["artistName"],
            artwork_url=row.get("artworkUrl100"),
        )

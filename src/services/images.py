"""Find images of artists, albums, songs and events."""

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from functools import partial

from src.adapters.spotify import SpotifyClient
from src.config import ImageKind
from src.core.errors import guard_parsing
from src.core.schema import Image, JsonObject, ToolResult
from src.services.common import (
    Attempt,
    build_result,
    dedupe_items,
    pick_limit,
    try_fetch,
)

ImageFinder = Callable[[str, int], Sequence[Image]]


class ImageService:
    """Finds images, trying each kind's sources in order."""

    def __init__(
        self,
        finders: Mapping[str, ImageFinder],
        sources: Mapping[ImageKind, Sequence[str]],
        default_limit: int,
        max_limit: int,
    ) -> None:
        """Set up the service.

        Args:
            finders: Each source's image search, by source name. A finder
                takes the query and the limit.
            sources: The source names to try for each kind, in order.
            default_limit: The number of images when none is asked for.
            max_limit: The most images one call returns.

        Raises:
            ValueError: A kind names a source that has no finder.
        """
        unknown = {name for names in sources.values() for name in names}
        unknown -= finders.keys()
        if unknown:
            raise ValueError(f"No image finder for: {', '.join(sorted(unknown))}")
        self._finders = finders
        self._sources = sources
        self._default_limit = default_limit
        self._max_limit = max_limit

    def search_images(
        self, query: str, kind: ImageKind, limit: int | None = None
    ) -> ToolResult[Image]:
        """Search the kind's sources in order, until one finds images.

        Args:
            query: What the image shows, such as an artist and an event.
            kind: One of the kinds in `sources`. The model may send any text,
                so it is checked.
            limit: The maximum number of images.

        Returns:
            The images from the first source that finds any, without repeated
            image links. Sources that failed before it become warnings.
        """
        if kind not in self._sources:
            kinds = ", ".join(self._sources)
            return ToolResult(error=f"Unknown kind {kind!r}. Use one of {kinds}.")
        size = pick_limit(limit, self._default_limit, self._max_limit)
        attempts: list[Attempt[Image]] = []
        for name in self._sources[kind]:
            attempts.append(try_fetch(name, partial(self._finders[name], query, size)))
            if attempts[-1].items:
                break
        unique = dedupe_items(attempts[-1].items, lambda image: image.image_url)
        return build_result(
            unique[:size],
            attempts,
            empty_note="No images found. Try a shorter query or another kind.",
        )


class SpotifyImages:
    """Finds the official Spotify image of an artist, album or song.

    Each finder returns at most one image: the one of Spotify's best match.
    """

    def __init__(self, spotify: SpotifyClient) -> None:
        """Set up the finders.

        Args:
            spotify: Searches the Spotify catalog.
        """
        self._spotify = spotify

    def find_artist_images(self, query: str, limit: int) -> list[Image]:
        """Find the artist's image.

        Args:
            query: The artist name.
            limit: Not used. An artist has one image.

        Returns:
            The image, or nothing if no artist or image is found.

        Raises:
            ProviderError: The call failed.
        """
        artist = self._spotify.find_artist(query)
        if artist is None:
            return []
        with guard_parsing(self._spotify.source):
            return self._build_images(artist, artist["images"], artist["name"])

    def find_album_images(self, query: str, limit: int) -> list[Image]:
        """Find the album's cover.

        Args:
            query: The album title, with the artist if known.
            limit: Not used. An album has one cover.

        Returns:
            The cover, or nothing if no album or cover is found.

        Raises:
            ProviderError: The call failed.
        """
        album = self._spotify.find_album(query)
        if album is None:
            return []
        with guard_parsing(self._spotify.source):
            caption = self._name_with_artists(album)
            return self._build_images(album, album["images"], caption)

    def find_song_images(self, query: str, limit: int) -> list[Image]:
        """Find the cover of the song's single or album.

        Args:
            query: The song title, with the artist if known.
            limit: Not used. A song has one cover.

        Returns:
            The cover, linked to the song's page, or nothing if no song or
            cover is found.

        Raises:
            ProviderError: The call failed.
        """
        track = self._spotify.find_track(query)
        if track is None:
            return []
        with guard_parsing(self._spotify.source):
            caption = self._name_with_artists(track)
            return self._build_images(track, track["album"]["images"], caption)

    def _build_images(
        self, entry: JsonObject, images: list[JsonObject], caption: str
    ) -> list[Image]:
        """Turn a catalog entry and its images into one Image.

        Args:
            entry: The artist, album or track. Gives the page link.
            images: Spotify's sizes of the image.
            caption: The text that names the entry.

        Returns:
            The image, with the widest size and the narrowest as thumbnail.
            Nothing if there are no sizes.
        """
        if not images:
            return []
        by_width = sorted(images, key=lambda image: image.get("width") or 0)
        return [
            Image(
                source=self._spotify.source,
                url=entry["external_urls"]["spotify"],
                fetched_at=dt.datetime.now(dt.UTC),
                image_url=by_width[-1]["url"],
                thumbnail_url=by_width[0]["url"],
                caption=caption,
                match="catalog",
            )
        ]

    @staticmethod
    def _name_with_artists(entry: JsonObject) -> str:
        """Return an album or track name with its artists.

        Args:
            entry: The album or track.

        Returns:
            Text such as "U87 by Eason Chan".
        """
        artists = ", ".join(artist["name"] for artist in entry["artists"])
        return f"{entry['name']} by {artists}"

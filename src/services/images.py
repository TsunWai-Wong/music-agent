"""Find images of artists, albums, songs and events."""

import datetime as dt
from collections.abc import Callable, Sequence
from functools import partial

from src.adapters.brave import BraveAdapter
from src.adapters.itunes import ItunesAdapter
from src.adapters.spotify import SpotifyClient
from src.adapters.wiki_commons import WikiCommonsAdapter
from src.config import ImageKind, Settings
from src.core.errors import guard_parsing
from src.core.schema import Image, ItunesAlbum, ItunesTrack, JsonObject, ToolResult
from src.services.common import (
    Attempt,
    build_result,
    dedupe_items,
    pick_limit,
    try_fetch,
)

_ImageFinder = Callable[[str, int], Sequence[Image]]


class ImageService:
    """Finds images, trying each kind's sources in order.

    Spotify and iTunes give a catalog's official images. Wikimedia Commons
    searches free photos, and Brave searches the web.
    """

    def __init__(
        self,
        brave: BraveAdapter,
        spotify: SpotifyClient,
        itunes: ItunesAdapter,
        wiki_commons: WikiCommonsAdapter,
        settings: Settings,
    ) -> None:
        """Set up the service.

        Args:
            brave: Searches images on the web.
            spotify: Searches the Spotify catalog.
            itunes: Searches the iTunes Store.
            wiki_commons: Searches photos on Wikimedia Commons.
            settings: Gives each kind's sources, the limits and the size of
                iTunes covers.

        Raises:
            ValueError: A kind names a source that has no finder.
        """
        self._spotify = spotify
        self._itunes = itunes
        self._sources = settings.image_sources
        self._default_limit = settings.image_limit
        self._max_limit = settings.result_limit_max
        self._artwork_size = settings.itunes_artwork_size
        self._finders: dict[str, _ImageFinder] = {
            "brave": brave.search_images,
            "spotify_artist": self._find_spotify_artist,
            "spotify_album": self._find_spotify_album,
            "spotify_song": self._find_spotify_song,
            "itunes_album": self._find_itunes_album,
            "itunes_song": self._find_itunes_song,
            "wiki_commons": wiki_commons.search_images,
        }
        unknown = {name for names in self._sources.values() for name in names}
        unknown -= self._finders.keys()
        if unknown:
            raise ValueError(f"No image finder for: {', '.join(sorted(unknown))}")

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

    def _find_spotify_artist(self, query: str, limit: int) -> list[Image]:
        """Find the artist's image on Spotify.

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
            return self._build_spotify_image(artist, artist["images"], artist["name"])

    def _find_spotify_album(self, query: str, limit: int) -> list[Image]:
        """Find the album's cover on Spotify.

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
            return self._build_spotify_image(album, album["images"], caption)

    def _find_spotify_song(self, query: str, limit: int) -> list[Image]:
        """Find the cover of the song's single or album on Spotify.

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
            return self._build_spotify_image(track, track["album"]["images"], caption)

    def _find_itunes_album(self, query: str, limit: int) -> list[Image]:
        """Find album covers in the iTunes Store.

        Args:
            query: The album title, with the artist if known.
            limit: The maximum number of albums.

        Returns:
            Each found album's cover, best match first.

        Raises:
            ProviderError: The call failed.
        """
        return self._build_itunes_images(self._itunes.search_albums(query, limit))

    def _find_itunes_song(self, query: str, limit: int) -> list[Image]:
        """Find song covers in the iTunes Store.

        Args:
            query: The song title, with the artist if known.
            limit: The maximum number of songs.

        Returns:
            Each found song's cover, linked to the song's page, best match
            first.

        Raises:
            ProviderError: The call failed.
        """
        return self._build_itunes_images(self._itunes.search_songs(query, limit))

    def _build_spotify_image(
        self, entry: JsonObject, images: list[JsonObject], caption: str
    ) -> list[Image]:
        """Turn a Spotify entry and its images into one Image.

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

    def _build_itunes_images(
        self, entries: Sequence[ItunesAlbum | ItunesTrack]
    ) -> list[Image]:
        """Turn iTunes albums or songs into their covers.

        Args:
            entries: The albums or songs. Those without a cover are skipped.

        Returns:
            The covers at the set size, with the 100-pixel cover as thumbnail.
        """
        size = f"{self._artwork_size}x{self._artwork_size}bb"
        return [
            Image(
                source=entry.source,
                url=entry.url,
                fetched_at=entry.fetched_at,
                image_url=entry.artwork_url.replace("100x100bb", size),
                thumbnail_url=entry.artwork_url,
                caption=f"{entry.title} by {entry.artist}",
                match="catalog",
            )
            for entry in entries
            if entry.artwork_url
        ]

    @staticmethod
    def _name_with_artists(entry: JsonObject) -> str:
        """Return a Spotify album or track name with its artists.

        Args:
            entry: The album or track.

        Returns:
            Text such as "U87 by Eason Chan".
        """
        artists = ", ".join(artist["name"] for artist in entry["artists"])
        return f"{entry['name']} by {artists}"

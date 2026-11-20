"""Tests for image search with Brave, Spotify, iTunes, Wikimedia Commons and
ImageService. No network.
"""

import datetime as dt
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

import httpx
import pytest
from pydantic import SecretStr

from src.adapters.brave import BraveAdapter
from src.adapters.itunes import ItunesAdapter
from src.adapters.spotify import SpotifyClient
from src.adapters.wiki_commons import WikiCommonsAdapter
from src.config import ImageKind, Settings
from src.core.cache import Fetched
from src.core.errors import ProviderError
from src.core.http import HttpClient, ParamValue
from src.core.schema import Image, ItunesAlbum, ItunesTrack, JsonObject
from src.services.images import ImageService

_FETCHED_AT = dt.datetime(2026, 11, 20, tzinfo=dt.UTC)

_RESULT = {
    "title": "<strong>陳奕迅</strong> wins at the Golden Melody Awards",
    "url": "https://news.test/eason-gma",
    "thumbnail": {"src": "https://imgs.test/thumb.jpg"},
    "properties": {"url": "https://news.test/eason.jpg"},
}

# Out of order, to check that sizes are picked by width.
_SIZES = [
    {"url": "https://i.scdn.test/300", "width": 300, "height": 300},
    {"url": "https://i.scdn.test/640", "width": 640, "height": 640},
    {"url": "https://i.scdn.test/64", "width": 64, "height": 64},
]
_ARTIST = {
    "name": "Eason Chan",
    "external_urls": {"spotify": "https://open.spotify.test/artist/1"},
    "images": _SIZES,
}
_ALBUM = {
    "name": "U87",
    "artists": [{"name": "Eason Chan"}],
    "external_urls": {"spotify": "https://open.spotify.test/album/2"},
    "images": _SIZES,
}
_TRACK = {
    "name": "Shall We Talk",
    "artists": [{"name": "Eason Chan"}, {"name": "Guest"}],
    "external_urls": {"spotify": "https://open.spotify.test/track/3"},
    "album": _ALBUM,
}

_U87_COVER = "https://is1.mzstatic.test/u87/100x100bb.jpg"
_ITUNES_ALBUM = ItunesAlbum(
    source="itunes",
    url="https://music.test/album/u87",
    fetched_at=_FETCHED_AT,
    title="U87",
    artist="Eason Chan",
    artwork_url=_U87_COVER,
)
_ITUNES_SONG = ItunesTrack(
    source="itunes",
    url="https://music.test/album/u87?i=3",
    fetched_at=_FETCHED_AT,
    title="Shall We Talk",
    artist="Eason Chan",
    artwork_url=_U87_COVER,
)


class _FakeHttp:
    """Stands in for HttpClient. Records calls and returns a set reply."""

    def __init__(self, data: JsonObject) -> None:
        """Set up the fake.

        Args:
            data: The JSON that get_json returns.
        """
        self.source = "brave"
        self.data = data
        self.calls: list[tuple[str, dict[str, ParamValue]]] = []

    def get_json(self, path: str, params: Mapping[str, ParamValue]) -> Fetched:
        """Record the call and return the set JSON.

        Args:
            path: The path after the base URL.
            params: The query params.

        Returns:
            The set JSON.
        """
        self.calls.append((path, dict(params)))
        return Fetched(self.data, _FETCHED_AT)


class _FakeBrave:
    """Stands in for BraveAdapter's image search."""

    source = "brave"

    def __init__(
        self, calls: list[str], images: Sequence[Image] = (), fail: bool = False
    ) -> None:
        """Set up the fake.

        Args:
            calls: The list each search adds the source's name to.
            images: What every search returns.
            fail: Whether every search fails instead.
        """
        self.calls = calls
        self.images = images
        self.fail = fail

    def search_images(self, query: str, limit: int) -> list[Image]:
        """Record the search and return the set images.

        Args:
            query: The search text.
            limit: The maximum number of images.

        Returns:
            The set images.

        Raises:
            ProviderError: The fake is set to fail.
        """
        self.calls.append(self.source)
        if self.fail:
            raise ProviderError(self.source, "HTTP 500")
        return list(self.images)


class _FakeWikiCommons(_FakeBrave):
    """Stands in for WikiCommonsAdapter's image search."""

    source = "wiki_commons"


class _FakeSpotify:
    """Stands in for SpotifyClient's catalog search. Returns a set entry."""

    source = "spotify"

    def __init__(
        self, calls: list[str], found: JsonObject | None = None, fail: bool = False
    ) -> None:
        """Set up the fake.

        Args:
            calls: The list each search adds "spotify" to.
            found: What every search returns.
            fail: Whether every search fails instead.
        """
        self.calls = calls
        self.found = found
        self.fail = fail

    def find_artist(self, name: str) -> JsonObject | None:
        """Record the search and return the set entry.

        Args:
            name: The artist name.

        Returns:
            The set entry.
        """
        return self._find()

    def find_album(self, query: str) -> JsonObject | None:
        """Record the search and return the set entry.

        Args:
            query: The search text.

        Returns:
            The set entry.
        """
        return self._find()

    def find_track(self, title: str, artist: str | None = None) -> JsonObject | None:
        """Record the search and return the set entry.

        Args:
            title: The search text.
            artist: Not used.

        Returns:
            The set entry.
        """
        return self._find()

    def _find(self) -> JsonObject | None:
        """Record a search and return the set entry.

        Returns:
            The set entry.

        Raises:
            ProviderError: The fake is set to fail.
        """
        self.calls.append(self.source)
        if self.fail:
            raise ProviderError(self.source, "HTTP 500")
        return self.found


class _FakeItunes:
    """Stands in for ItunesAdapter's song and album search."""

    source = "itunes"

    def __init__(
        self,
        calls: list[str],
        albums: Sequence[ItunesAlbum] = (),
        songs: Sequence[ItunesTrack] = (),
    ) -> None:
        """Set up the fake.

        Args:
            calls: The list each search adds "itunes" to.
            albums: What every album search returns.
            songs: What every song search returns.
        """
        self.calls = calls
        self.albums = albums
        self.songs = songs
        self.limits: list[int] = []

    def search_albums(self, term: str, limit: int) -> list[ItunesAlbum]:
        """Record the search and return the set albums.

        Args:
            term: The search text.
            limit: The maximum number of albums.

        Returns:
            The set albums.
        """
        self.calls.append(self.source)
        self.limits.append(limit)
        return list(self.albums)

    def search_songs(self, term: str, limit: int) -> list[ItunesTrack]:
        """Record the search and return the set songs.

        Args:
            term: The search text.
            limit: The maximum number of songs.

        Returns:
            The set songs.
        """
        self.calls.append(self.source)
        self.limits.append(limit)
        return list(self.songs)


def _build_service(
    sources: Mapping[ImageKind, list[str]] | None = None,
    brave: _FakeBrave | None = None,
    spotify: _FakeSpotify | SpotifyClient | None = None,
    itunes: _FakeItunes | None = None,
    wiki_commons: _FakeWikiCommons | None = None,
) -> ImageService:
    """Build a service on fake clients. A client not given finds nothing.

    The default limit is 5, the maximum 20, and iTunes covers are 600 pixels.

    Args:
        sources: The source names for each kind, in order. None keeps the
            ones in config.toml.
        brave: The web image search.
        spotify: The Spotify catalog search.
        itunes: The iTunes Store search.
        wiki_commons: The Wikimedia Commons photo search.

    Returns:
        The service.
    """
    unused: list[str] = []
    update: dict[str, object] = {
        "image_limit": 5,
        "result_limit_max": 20,
        "itunes_artwork_size": 600,
    }
    if sources is not None:
        update["image_sources"] = sources
    return ImageService(
        cast(BraveAdapter, brave or _FakeBrave(unused)),
        cast(SpotifyClient, spotify or _FakeSpotify(unused)),
        cast(ItunesAdapter, itunes or _FakeItunes(unused)),
        cast(WikiCommonsAdapter, wiki_commons or _FakeWikiCommons(unused)),
        Settings().model_copy(update=update),
    )


def _make_image(image_url: str) -> Image:
    """Build a Brave image for the service tests.

    Args:
        image_url: The image link.

    Returns:
        The image.
    """
    return Image(
        source="brave",
        url="https://page.test/",
        fetched_at=_FETCHED_AT,
        image_url=image_url,
        caption="A photo",
        match="web",
    )


def test_brave_reads_fields() -> None:
    """Every field of a Brave image result is read."""
    fake = _FakeHttp({"results": [_RESULT]})
    [image] = BraveAdapter(cast(HttpClient, fake)).search_images("陳奕迅 金曲獎", 5)
    assert fake.calls == [("images/search", {"q": "陳奕迅 金曲獎", "count": 5})]
    assert image.source == "brave"
    assert image.url == "https://news.test/eason-gma"
    assert image.fetched_at == _FETCHED_AT
    assert image.image_url == "https://news.test/eason.jpg"
    assert image.thumbnail_url == "https://imgs.test/thumb.jpg"
    assert image.caption == "陳奕迅 wins at the Golden Melody Awards"
    assert image.match == "web"


def test_brave_skips_results_without_an_image_link() -> None:
    """A result with no image link is dropped. One with no thumbnail is kept."""
    no_link = {**_RESULT, "properties": {}}
    no_thumbnail = {key: value for key, value in _RESULT.items() if key != "thumbnail"}
    fake = _FakeHttp({"results": [no_link, no_thumbnail]})
    [image] = BraveAdapter(cast(HttpClient, fake)).search_images("eason", 5)
    assert image.thumbnail_url is None


def test_brave_bad_reply_fails() -> None:
    """A result with no page link is a provider error."""
    no_page = {key: value for key, value in _RESULT.items() if key != "url"}
    fake = _FakeHttp({"results": [no_page]})
    with pytest.raises(ProviderError):
        BraveAdapter(cast(HttpClient, fake)).search_images("eason", 5)


def test_spotify_artist_image() -> None:
    """An artist gives its widest image, narrowest thumbnail and page."""
    service = _build_service(
        {"artist": ["spotify_artist"]}, spotify=_FakeSpotify([], _ARTIST)
    )
    [image] = service.search_images("Eason Chan", "artist").items
    assert image.source == "spotify"
    assert image.url == "https://open.spotify.test/artist/1"
    assert image.image_url == "https://i.scdn.test/640"
    assert image.thumbnail_url == "https://i.scdn.test/64"
    assert image.caption == "Eason Chan"
    assert image.match == "catalog"


def test_spotify_album_image() -> None:
    """An album gives its cover, captioned with its artist."""
    service = _build_service(
        {"album": ["spotify_album"]}, spotify=_FakeSpotify([], _ALBUM)
    )
    [image] = service.search_images("U87", "album").items
    assert image.url == "https://open.spotify.test/album/2"
    assert image.image_url == "https://i.scdn.test/640"
    assert image.caption == "U87 by Eason Chan"
    assert image.match == "catalog"


def test_spotify_song_image() -> None:
    """A song gives its album's cover, linked to the song's own page."""
    service = _build_service(
        {"song": ["spotify_song"]}, spotify=_FakeSpotify([], _TRACK)
    )
    [image] = service.search_images("Shall We Talk", "song").items
    assert image.url == "https://open.spotify.test/track/3"
    assert image.image_url == "https://i.scdn.test/640"
    assert image.thumbnail_url == "https://i.scdn.test/64"
    assert image.caption == "Shall We Talk by Eason Chan, Guest"
    assert image.match == "catalog"


def test_spotify_no_match_finds_nothing() -> None:
    """No search result gives no image."""
    service = _build_service(
        {
            "artist": ["spotify_artist"],
            "album": ["spotify_album"],
            "song": ["spotify_song"],
        },
        spotify=_FakeSpotify([]),
    )
    for kind in ("artist", "album", "song"):
        result = service.search_images("zzzz", cast(ImageKind, kind))
        assert result.items == []
        assert result.error is None


def test_spotify_bad_reply_fails() -> None:
    """An entry with no page link is a provider error."""
    no_page = {key: val for key, val in _ARTIST.items() if key != "external_urls"}
    service = _build_service(
        {"artist": ["spotify_artist"]}, spotify=_FakeSpotify([], no_page)
    )
    result = service.search_images("Eason Chan", "artist")
    assert result.error == "spotify failed: unexpected response"


def test_spotify_without_images_moves_on() -> None:
    """When Spotify's match has no images, the next source is tried."""
    calls: list[str] = []
    service = _build_service(
        {"artist": ["spotify_artist", "brave"]},
        brave=_FakeBrave(calls, [_make_image("a.jpg")]),
        spotify=_FakeSpotify(calls, {**_ARTIST, "images": []}),
    )
    result = service.search_images("Eason Chan", "artist")
    assert calls == ["spotify", "brave"]
    assert [image.source for image in result.items] == ["brave"]


def test_spotify_without_login_warns(tmp_path: Path) -> None:
    """With no Spotify login, Brave's images come back with a warning."""
    settings = Settings().model_copy(
        update={
            "user_env_dir": tmp_path,
            "spotify_client_id": "client-id",
            "spotify_client_secret": SecretStr("client-secret"),
        }
    )

    def refuse(request: httpx.Request) -> httpx.Response:
        """Fail the test if a request is sent.

        Args:
            request: The request.

        Returns:
            Never returns.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError(f"Unexpected request to {request.url}")

    http = httpx.Client(transport=httpx.MockTransport(refuse))
    service = _build_service(
        {"artist": ["spotify_artist", "brave"]},
        brave=_FakeBrave([], [_make_image("a.jpg")]),
        spotify=SpotifyClient(settings, "alice", http),
    )
    result = service.search_images("Eason Chan", "artist")
    assert [image.source for image in result.items] == ["brave"]
    assert result.sources_used == ["brave"]
    [warning] = result.warnings
    assert warning.startswith("spotify failed: the user is not logged in")
    assert result.error is None


def test_itunes_album_cover() -> None:
    """An album gives its cover at the set size, linked to its store page."""
    itunes = _FakeItunes([], albums=[_ITUNES_ALBUM])
    service = _build_service({"album": ["itunes_album"]}, itunes=itunes)
    [image] = service.search_images("U87 Eason Chan", "album").items
    assert itunes.limits == [5]
    assert image.source == "itunes"
    assert image.url == "https://music.test/album/u87"
    assert image.fetched_at == _FETCHED_AT
    assert image.image_url == "https://is1.mzstatic.test/u87/600x600bb.jpg"
    assert image.thumbnail_url == _U87_COVER
    assert image.caption == "U87 by Eason Chan"
    assert image.match == "catalog"


def test_itunes_song_covers() -> None:
    """Each song gives its cover once. Songs without a cover are skipped."""
    same_album = _ITUNES_SONG.model_copy(update={"title": "Lonely Christmas"})
    no_cover = _ITUNES_SONG.model_copy(update={"artwork_url": None})
    other_album = _ITUNES_SONG.model_copy(
        update={
            "url": "https://music.test/album/live?i=9",
            "artwork_url": "https://is1.mzstatic.test/live/100x100bb.jpg",
        }
    )
    itunes = _FakeItunes([], songs=[_ITUNES_SONG, same_album, no_cover, other_album])
    service = _build_service({"song": ["itunes_song"]}, itunes=itunes)
    result = service.search_images("Shall We Talk", "song", limit=3)
    assert itunes.limits == [3]
    assert [image.image_url for image in result.items] == [
        "https://is1.mzstatic.test/u87/600x600bb.jpg",
        "https://is1.mzstatic.test/live/600x600bb.jpg",
    ]
    first = result.items[0]
    assert first.url == "https://music.test/album/u87?i=3"
    assert first.caption == "Shall We Talk by Eason Chan"
    assert first.match == "catalog"


@pytest.mark.parametrize("kind", ["album", "song"])
def test_spotify_failing_falls_back_to_itunes(kind: ImageKind) -> None:
    """With config.toml's order, iTunes comes after Spotify and before Brave."""
    calls: list[str] = []
    service = _build_service(
        brave=_FakeBrave(calls, [_make_image("a.jpg")]),
        spotify=_FakeSpotify(calls, fail=True),
        itunes=_FakeItunes(calls, albums=[_ITUNES_ALBUM], songs=[_ITUNES_SONG]),
    )
    result = service.search_images("U87 Eason Chan", kind)
    assert calls == ["spotify", "itunes"]
    assert [image.source for image in result.items] == ["itunes"]
    assert result.sources_used == [f"itunes_{kind}"]
    assert result.warnings == ["spotify failed: HTTP 500"]


@pytest.mark.parametrize("kind", ["album", "song"])
def test_itunes_empty_falls_back_to_brave(kind: ImageKind) -> None:
    """With config.toml's order, Brave is tried when iTunes finds nothing."""
    calls: list[str] = []
    service = _build_service(
        brave=_FakeBrave(calls, [_make_image("a.jpg")]),
        spotify=_FakeSpotify(calls),
        itunes=_FakeItunes(calls),
    )
    result = service.search_images("U87 Eason Chan", kind)
    assert calls == ["spotify", "itunes", "brave"]
    assert [image.source for image in result.items] == ["brave"]


@pytest.mark.parametrize(
    ("kind", "found"), [("artist", _ARTIST), ("album", _ALBUM), ("song", _TRACK)]
)
def test_spotify_match_stops_the_search(kind: ImageKind, found: JsonObject) -> None:
    """With config.toml's order, no other source is called after Spotify."""
    calls: list[str] = []
    service = _build_service(
        brave=_FakeBrave(calls, [_make_image("a.jpg")]),
        spotify=_FakeSpotify(calls, found),
        itunes=_FakeItunes(calls, albums=[_ITUNES_ALBUM], songs=[_ITUNES_SONG]),
        wiki_commons=_FakeWikiCommons(calls, [_make_image("b.jpg")]),
    )
    result = service.search_images("U87 Eason Chan", kind)
    assert calls == ["spotify"]
    assert [image.source for image in result.items] == ["spotify"]


def test_spotify_failing_falls_back_to_wiki_commons() -> None:
    """With config.toml's order, an artist's photos come from Commons next."""
    calls: list[str] = []
    service = _build_service(
        brave=_FakeBrave(calls, [_make_image("a.jpg")]),
        spotify=_FakeSpotify(calls, fail=True),
        wiki_commons=_FakeWikiCommons(calls, [_make_image("b.jpg")]),
    )
    result = service.search_images("Eason Chan", "artist")
    assert calls == ["spotify", "wiki_commons"]
    assert [image.image_url for image in result.items] == ["b.jpg"]
    assert result.sources_used == ["wiki_commons"]
    assert result.warnings == ["spotify failed: HTTP 500"]


def test_wiki_commons_empty_falls_back_to_brave() -> None:
    """With config.toml's order, Brave is tried when Commons finds nothing."""
    calls: list[str] = []
    service = _build_service(
        brave=_FakeBrave(calls, [_make_image("a.jpg")]),
        spotify=_FakeSpotify(calls),
        wiki_commons=_FakeWikiCommons(calls),
    )
    result = service.search_images("Eason Chan", "artist")
    assert calls == ["spotify", "wiki_commons", "brave"]
    assert [image.image_url for image in result.items] == ["a.jpg"]


def test_every_source_failing_is_an_error() -> None:
    """When no source works, the result has only an error."""
    service = _build_service({"song": ["brave"]}, brave=_FakeBrave([], fail=True))
    result = service.search_images("k歌之王", "song")
    assert result.items == []
    assert result.error == "brave failed: HTTP 500"


def test_no_images_gives_a_note() -> None:
    """Sources that work but find nothing give a hint."""
    service = _build_service({"other": ["brave"]})
    result = service.search_images("nothing", "other")
    assert result.items == []
    assert result.error is None
    assert len(result.warnings) == 1


def test_repeated_image_links_are_dropped() -> None:
    """Images with the same link are kept once, then cut to the limit."""
    images = [_make_image(name) for name in ["a.jpg", "a.jpg", "b.jpg", "c.jpg"]]
    service = _build_service({"event": ["brave"]}, brave=_FakeBrave([], images))
    result = service.search_images("eason", "event", limit=2)
    assert [image.image_url for image in result.items] == ["a.jpg", "b.jpg"]


def test_unknown_kind_is_an_error() -> None:
    """A kind with no sources is refused without calling any source."""
    calls: list[str] = []
    service = _build_service({"artist": ["brave"]}, brave=_FakeBrave(calls))
    result = service.search_images("eason", cast(ImageKind, "poster"))
    assert calls == []
    assert result.error == "Unknown kind 'poster'. Use one of artist."


def test_unknown_source_fails_at_startup() -> None:
    """A kind that names a source with no finder is a setup error."""
    with pytest.raises(ValueError, match="flickr"):
        _build_service({"artist": ["flickr"]})

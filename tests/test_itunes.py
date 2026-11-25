"""Tests for the iTunes adapter and HttpClient.get_bytes. No network."""

import datetime as dt
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import httpx
import pytest

from src.adapters import build_adapters
from src.adapters.itunes import ItunesAdapter
from src.config import Settings
from src.core.cache import DiskCache, Fetched
from src.core.errors import ProviderError
from src.core.http import HttpClient, ParamValue
from src.core.rate_limit import RateLimiter
from src.core.schema import JsonObject

_FETCHED_AT = dt.datetime(2026, 11, 18, tzinfo=dt.UTC)

_ROW: JsonObject = {
    "wrapperType": "track",
    "kind": "song",
    "trackName": "Billie Jean",
    "artistName": "Michael Jackson",
    "collectionName": "Thriller",
    "primaryGenreName": "Pop",
    "trackTimeMillis": 293827,
    "releaseDate": "1982-11-30T08:00:00Z",
    "artworkUrl100": "https://art.test/100x100bb.jpg",
    "previewUrl": "https://audio.test/preview.m4a",
    "trackViewUrl": "https://music.test/us/album/thriller?i=1",
}

_ALBUM_ROW = {
    "wrapperType": "collection",
    "collectionType": "Album",
    "collectionName": "Thriller",
    "artistName": "Michael Jackson",
    "artworkUrl100": "https://art.test/100x100bb.jpg",
    "collectionViewUrl": "https://music.test/us/album/thriller",
}


class _FakeHttp:
    """Stands in for HttpClient. Records calls and returns set replies."""

    def __init__(self, data: JsonObject, content: bytes = b"") -> None:
        """Set up the fake.

        Args:
            data: The JSON that get_json returns.
            content: The bytes that get_bytes returns.
        """
        self.source = "itunes"
        self.data = data
        self.content = content
        self.calls: list[tuple[str, dict[str, ParamValue]]] = []
        self.downloads: list[str] = []

    def get_json(self, path: str, params: Mapping[str, ParamValue]) -> Fetched:
        """Record the call and return the set JSON."""
        self.calls.append((path, dict(params)))
        return Fetched(self.data, _FETCHED_AT)

    def get_bytes(self, url: str) -> bytes:
        """Record the download and return the set bytes."""
        self.downloads.append(url)
        return self.content


def _make_adapter(fake: _FakeHttp) -> ItunesAdapter:
    """Return an adapter for the US store that calls the fake."""
    return ItunesAdapter(cast(HttpClient, fake), country="US")


def _make_client(
    tmp_path: Path, replies: list[httpx.Response]
) -> tuple[HttpClient, list[httpx.Request]]:
    """Return a real HttpClient that answers from a list of replies.

    It has one retry, no waits and a secret auth param.

    Returns:
        The client, and the list its requests are recorded in.
    """
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        """Record the request and return the next reply."""
        requests.append(request)
        return replies.pop(0)

    client = HttpClient(
        source="itunes",
        base_url="https://api.test",
        timeout_s=1.0,
        retries=1,
        backoff_s=0.0,
        max_retry_wait_s=1.0,
        limiter=RateLimiter(0.0),
        cache=DiskCache(tmp_path),
        ttl_s=0,
        auth_params={"key": "secret"},
    )
    client._client = httpx.Client(transport=httpx.MockTransport(answer))
    return client, requests


def test_search_reads_fields() -> None:
    """Every field of a search result is read."""
    fake = _FakeHttp({"resultCount": 1, "results": [_ROW]})
    [track] = _make_adapter(fake).search_songs("billie jean michael jackson", 5)
    assert track.source == "itunes"
    assert track.url == _ROW["trackViewUrl"]
    assert track.fetched_at == _FETCHED_AT
    assert track.title == "Billie Jean"
    assert track.artist == "Michael Jackson"
    assert track.album == "Thriller"
    assert track.genre == "Pop"
    assert track.duration_s == 294
    assert track.release_date == dt.date(1982, 11, 30)
    assert track.artwork_url == _ROW["artworkUrl100"]
    assert track.preview_url == _ROW["previewUrl"]


def test_search_sends_params() -> None:
    """The search asks for songs in the set store, up to the limit."""
    fake = _FakeHttp({"results": []})
    assert _make_adapter(fake).search_songs("billie jean", 3) == []
    assert fake.calls == [
        (
            "search",
            {
                "term": "billie jean",
                "media": "music",
                "entity": "song",
                "country": "US",
                "limit": 3,
            },
        )
    ]


def test_search_without_optional_fields() -> None:
    """A song with no preview, length or date still comes back."""
    row = {
        "trackName": "Demo",
        "artistName": "Someone",
        "trackViewUrl": "https://music.test/demo",
    }
    [track] = _make_adapter(_FakeHttp({"results": [row]})).search_songs("demo", 5)
    assert track.preview_url is None
    assert track.duration_s is None
    assert track.release_date is None


def test_search_malformed_reply() -> None:
    """A reply without results raises ProviderError."""
    with pytest.raises(ProviderError, match="unexpected response"):
        _make_adapter(_FakeHttp({"errorMessage": "bad"})).search_songs("x", 5)


def test_search_albums_reads_fields() -> None:
    """Every field of an album search result is read."""
    fake = _FakeHttp({"resultCount": 1, "results": [_ALBUM_ROW]})
    [album] = _make_adapter(fake).search_albums("thriller michael jackson", 5)
    assert album.source == "itunes"
    assert album.url == _ALBUM_ROW["collectionViewUrl"]
    assert album.fetched_at == _FETCHED_AT
    assert album.title == "Thriller"
    assert album.artist == "Michael Jackson"
    assert album.artwork_url == _ALBUM_ROW["artworkUrl100"]


def test_search_albums_sends_params() -> None:
    """The album search asks for albums in the set store, up to the limit."""
    fake = _FakeHttp({"results": []})
    assert _make_adapter(fake).search_albums("thriller", 3) == []
    assert fake.calls == [
        (
            "search",
            {
                "term": "thriller",
                "media": "music",
                "entity": "album",
                "country": "US",
                "limit": 3,
            },
        )
    ]


def test_search_albums_without_artwork() -> None:
    """An album with no cover still comes back."""
    row = {key: val for key, val in _ALBUM_ROW.items() if key != "artworkUrl100"}
    [album] = _make_adapter(_FakeHttp({"results": [row]})).search_albums("x", 5)
    assert album.artwork_url is None


def test_search_albums_malformed_reply() -> None:
    """An album with no store page raises ProviderError."""
    row = {key: val for key, val in _ALBUM_ROW.items() if key != "collectionViewUrl"}
    with pytest.raises(ProviderError, match="unexpected response"):
        _make_adapter(_FakeHttp({"results": [row]})).search_albums("x", 5)


def test_download_preview() -> None:
    """The preview's bytes come back from the client."""
    fake = _FakeHttp({}, content=b"audio")
    adapter = _make_adapter(fake)
    assert adapter.download_preview(_ROW["previewUrl"]) == b"audio"
    assert fake.downloads == [_ROW["previewUrl"]]


def test_get_bytes_retries_without_auth(tmp_path: Path) -> None:
    """A 500 is retried. The download never sends the auth params."""
    client, requests = _make_client(
        tmp_path, [httpx.Response(500), httpx.Response(200, content=b"audio")]
    )
    assert client.get_bytes("https://audio.test/preview.m4a") == b"audio"
    assert len(requests) == 2
    assert all("secret" not in str(r.url) for r in requests)


def test_get_bytes_fails_after_retries(tmp_path: Path) -> None:
    """A download that keeps failing raises ProviderError."""
    client, _ = _make_client(tmp_path, [httpx.Response(500), httpx.Response(500)])
    with pytest.raises(ProviderError, match="HTTP 500"):
        client.get_bytes("https://audio.test/preview.m4a")


def test_get_json_sends_auth(tmp_path: Path) -> None:
    """get_json still sends the auth params and reads the JSON."""
    client, requests = _make_client(tmp_path, [httpx.Response(200, json={"ok": True})])
    assert client.get_json("search", {"term": "x"}).data == {"ok": True}
    assert requests[0].url.params["key"] == "secret"


def test_build_adapters_has_itunes() -> None:
    """build_adapters finds the iTunes settings by name."""
    assert build_adapters(Settings()).itunes.source == "itunes"

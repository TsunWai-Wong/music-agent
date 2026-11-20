"""Tests for the Wikimedia Commons adapter. No network."""

import datetime as dt
from collections.abc import Mapping
from typing import cast

import pytest

from src.adapters import build_adapters
from src.adapters.wiki_commons import WikiCommonsAdapter
from src.config import Settings
from src.core.cache import Fetched
from src.core.errors import ProviderError
from src.core.http import HttpClient, ParamValue
from src.core.schema import JsonObject

_FETCHED_AT = dt.datetime(2026, 11, 20, tzinfo=dt.UTC)

_INFO: JsonObject = {
    "url": "https://upload.test/eason.jpg",
    "descriptionurl": "https://commons.test/wiki/File:Eason.jpg",
    "thumburl": "https://upload.test/320px-eason.jpg",
    "extmetadata": {
        "ImageDescription": {"value": "<b>Eason Chan</b> at an event &amp; a show"}
    },
}
_PAGE: JsonObject = {
    "index": 1,
    "title": "File:20181005 Eason Chan (1).jpg",
    "imageinfo": [_INFO],
}


class _FakeHttp:
    """Stands in for HttpClient. Records calls and returns a set reply."""

    def __init__(self, data: JsonObject) -> None:
        """Set up the fake.

        Args:
            data: The JSON that get_json returns.
        """
        self.source = "wiki_commons"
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


def _make_adapter(fake: _FakeHttp) -> WikiCommonsAdapter:
    """Return an adapter with 320-pixel thumbnails that calls the fake.

    Args:
        fake: The fake client.

    Returns:
        The adapter.
    """
    return WikiCommonsAdapter(cast(HttpClient, fake), thumb_width=320)


def test_search_reads_fields() -> None:
    """Every field is read, and the caption is plain text."""
    fake = _FakeHttp({"query": {"pages": [_PAGE]}})
    [image] = _make_adapter(fake).search_images("Eason Chan", 5)
    assert image.source == "wiki_commons"
    assert image.url == "https://commons.test/wiki/File:Eason.jpg"
    assert image.fetched_at == _FETCHED_AT
    assert image.image_url == "https://upload.test/eason.jpg"
    assert image.thumbnail_url == "https://upload.test/320px-eason.jpg"
    assert image.caption == "Eason Chan at an event & a show"
    assert image.match == "web"


def test_search_sends_params() -> None:
    """The search asks for bitmap files, with thumbnails at the set width."""
    fake = _FakeHttp({"batchcomplete": True})
    _make_adapter(fake).search_images("Eason Chan", 3)
    [(path, params)] = fake.calls
    assert path == ""
    assert params["gsrsearch"] == "Eason Chan filetype:bitmap"
    assert params["gsrnamespace"] == 6
    assert params["gsrlimit"] == 3
    assert params["iiurlwidth"] == 320


def test_no_match_finds_nothing() -> None:
    """A reply without "query" gives no images."""
    fake = _FakeHttp({"batchcomplete": True})
    assert _make_adapter(fake).search_images("zzzz", 5) == []


def test_pages_are_sorted_by_rank() -> None:
    """Pages come back in search rank order, and pages with no file are skipped."""
    second = {**_PAGE, "index": 2, "imageinfo": [{**_INFO, "url": "b.jpg"}]}
    no_file = {"index": 3, "title": "File:Missing.jpg"}
    fake = _FakeHttp({"query": {"pages": [no_file, second, _PAGE]}})
    images = _make_adapter(fake).search_images("x", 5)
    assert [image.image_url for image in images] == [_INFO["url"], "b.jpg"]


def test_caption_falls_back_to_title() -> None:
    """A photo without a description is captioned with its file name."""
    info = {key: val for key, val in _INFO.items() if key != "extmetadata"}
    fake = _FakeHttp({"query": {"pages": [{**_PAGE, "imageinfo": [info]}]}})
    [image] = _make_adapter(fake).search_images("x", 5)
    assert image.caption == "20181005 Eason Chan (1).jpg"


def test_malformed_reply() -> None:
    """A photo with no file page link raises ProviderError."""
    info = {key: val for key, val in _INFO.items() if key != "descriptionurl"}
    fake = _FakeHttp({"query": {"pages": [{**_PAGE, "imageinfo": [info]}]}})
    with pytest.raises(ProviderError, match="unexpected response"):
        _make_adapter(fake).search_images("x", 5)


def test_build_adapters_sends_user_agent() -> None:
    """build_adapters finds the settings by name and sends APP_USER_AGENT."""
    settings = Settings()
    adapter = build_adapters(settings).wiki_commons
    assert adapter.source == "wiki_commons"
    assert adapter._http._client.headers["User-Agent"] == settings.app_user_agent

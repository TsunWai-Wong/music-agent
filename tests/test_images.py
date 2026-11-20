"""Tests for Brave image search and ImageService. No network."""

import datetime as dt
from collections.abc import Mapping
from typing import cast

import pytest

from src.adapters.brave import BraveAdapter
from src.config import ImageKind
from src.core.cache import Fetched
from src.core.errors import ProviderError
from src.core.http import HttpClient, ParamValue
from src.core.schema import Image, JsonObject
from src.services.images import ImageFinder, ImageService

_FETCHED_AT = dt.datetime(2026, 11, 20, tzinfo=dt.UTC)

_RESULT = {
    "title": "<strong>陳奕迅</strong> wins at the Golden Melody Awards",
    "url": "https://news.test/eason-gma",
    "thumbnail": {"src": "https://imgs.test/thumb.jpg"},
    "properties": {"url": "https://news.test/eason.jpg"},
}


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


def _make_image(image_url: str, source: str = "brave") -> Image:
    """Build an image for the service tests.

    Args:
        image_url: The image link.
        source: The source that found it.

    Returns:
        The image.
    """
    return Image(
        source=source,
        url="https://page.test/",
        fetched_at=_FETCHED_AT,
        image_url=image_url,
        caption="A photo",
        match="web",
    )


def _return_images(images: list[Image], calls: list[str], name: str) -> ImageFinder:
    """Build a finder that records its call and returns set images.

    Args:
        images: What the finder returns.
        calls: The list each call's source name is added to.
        name: The source name to record.

    Returns:
        The finder.
    """

    def find(query: str, limit: int) -> list[Image]:
        """Record the call and return the set images.

        Args:
            query: The search text.
            limit: The maximum number of images.

        Returns:
            The set images.
        """
        calls.append(name)
        return images

    return find


def _fail(calls: list[str], name: str) -> ImageFinder:
    """Build a finder that records its call and fails.

    Args:
        calls: The list each call's source name is added to.
        name: The source name to record and fail with.

    Returns:
        The finder.
    """

    def find(query: str, limit: int) -> list[Image]:
        """Record the call and fail.

        Args:
            query: The search text.
            limit: The maximum number of images.

        Returns:
            Never returns.

        Raises:
            ProviderError: Always.
        """
        calls.append(name)
        raise ProviderError(name, "HTTP 500")

    return find


def _build_service(
    finders: Mapping[str, ImageFinder],
    sources: Mapping[ImageKind, list[str]],
) -> ImageService:
    """Build a service with a default limit of 5 and a maximum of 20.

    Args:
        finders: Each source's finder, by name.
        sources: The source names for each kind, in order.

    Returns:
        The service.
    """
    return ImageService(finders, sources, default_limit=5, max_limit=20)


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


def test_stops_at_the_first_source_with_images() -> None:
    """Later sources are not called once one finds images."""
    calls: list[str] = []
    service = _build_service(
        {
            "empty": _return_images([], calls, "empty"),
            "full": _return_images([_make_image("a.jpg", "full")], calls, "full"),
            "spare": _return_images([_make_image("b.jpg")], calls, "spare"),
        },
        {"artist": ["empty", "full", "spare"]},
    )
    result = service.search_images("eason", "artist")
    assert calls == ["empty", "full"]
    assert [image.image_url for image in result.items] == ["a.jpg"]
    assert result.sources_used == ["empty", "full"]
    assert result.warnings == []


def test_failed_source_becomes_a_warning() -> None:
    """A failed source is skipped with a warning."""
    calls: list[str] = []
    service = _build_service(
        {
            "broken": _fail(calls, "broken"),
            "brave": _return_images([_make_image("a.jpg")], calls, "brave"),
        },
        {"album": ["broken", "brave"]},
    )
    result = service.search_images("u87", "album")
    assert calls == ["broken", "brave"]
    assert len(result.items) == 1
    assert result.sources_used == ["brave"]
    assert result.warnings == ["broken failed: HTTP 500"]
    assert result.error is None


def test_every_source_failing_is_an_error() -> None:
    """When no source works, the result has only an error."""
    service = _build_service({"brave": _fail([], "brave")}, {"song": ["brave"]})
    result = service.search_images("k歌之王", "song")
    assert result.items == []
    assert result.error == "brave failed: HTTP 500"


def test_no_images_gives_a_note() -> None:
    """Sources that work but find nothing give a hint."""
    service = _build_service(
        {"brave": _return_images([], [], "brave")}, {"other": ["brave"]}
    )
    result = service.search_images("nothing", "other")
    assert result.items == []
    assert result.error is None
    assert len(result.warnings) == 1


def test_repeated_image_links_are_dropped() -> None:
    """Images with the same link are kept once, then cut to the limit."""
    images = [_make_image(name) for name in ["a.jpg", "a.jpg", "b.jpg", "c.jpg"]]
    service = _build_service(
        {"brave": _return_images(images, [], "brave")}, {"event": ["brave"]}
    )
    result = service.search_images("eason", "event", limit=2)
    assert [image.image_url for image in result.items] == ["a.jpg", "b.jpg"]


def test_unknown_kind_is_an_error() -> None:
    """A kind with no sources is refused without calling any source."""
    calls: list[str] = []
    service = _build_service(
        {"brave": _return_images([], calls, "brave")}, {"artist": ["brave"]}
    )
    result = service.search_images("eason", cast(ImageKind, "poster"))
    assert calls == []
    assert result.error == "Unknown kind 'poster'. Use one of artist."


def test_unknown_source_fails_at_startup() -> None:
    """A kind that names a source with no finder is a setup error."""
    with pytest.raises(ValueError, match="spotify"):
        _build_service({}, {"artist": ["spotify"]})

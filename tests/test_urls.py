"""Tests for putting URLs in a standard form."""

import pytest

from src.core.urls import normalize_url

_TRACKING = ["utm_*", "fbclid"]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://Example.COM/Path", "https://example.com/Path"),
        ("https://example.com:443/a", "https://example.com/a"),
        ("http://example.com:80/a", "http://example.com/a"),
        ("https://example.com:8443/a", "https://example.com:8443/a"),
        ("https://example.com/a/#top", "https://example.com/a"),
        ("https://example.com", "https://example.com/"),
        ("https://example.com/?b=2&a=1", "https://example.com/?a=1&b=2"),
        (
            "https://example.com/a?utm_source=x&id=7&fbclid=y",
            "https://example.com/a?id=7",
        ),
        ("https://example.com/a?UTM_Medium=x", "https://example.com/a"),
        ("https://user:secret@example.com/a", "https://example.com/a"),
        ("  https://example.com/a  ", "https://example.com/a"),
    ],
)
def test_normalize_url(url: str, expected: str) -> None:
    """Each URL comes back in its standard form.

    Args:
        url: The URL as found.
        expected: Its standard form.
    """
    assert normalize_url(url, _TRACKING) == expected


def test_two_spellings_of_one_page_match() -> None:
    """Case, a trailing slash, a fragment and tracking params don't matter."""
    first = normalize_url(
        "https://News.example.com/story/?utm_campaign=x#comments", _TRACKING
    )

    assert first == normalize_url("https://news.example.com/story", _TRACKING)


def test_unreadable_url_is_only_stripped() -> None:
    """A URL with a bad port comes back as it was, without spaces."""
    url = " https://example.com:abc/ "

    assert normalize_url(url, _TRACKING) == "https://example.com:abc/"

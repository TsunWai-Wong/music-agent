"""Tests for reading web pages: the text, the tool and the address check."""

import json
from typing import cast

import httpx
import pytest

from src.adapters.webpage import WebpageAdapter, check_public_host
from src.core.errors import ProviderError
from src.services.webpages import WebpageService
from src.tools.webpages import build_webpage_tools

_URL = "https://shop.example.com/album"


class _FakeWebpages:
    """Returns fixed HTML, or fails, instead of downloading a page."""

    source = "web"

    def __init__(self, html: str, error: ProviderError | None = None) -> None:
        """Set the HTML, or the error to raise.

        Args:
            html: The HTML of every page.
            error: Raised instead, if given.
        """
        self._html = html
        self._error = error

    def fetch_html(self, url: str) -> str:
        """Return the fixed HTML, or raise the error.

        Args:
            url: The page. Ignored.

        Returns:
            The HTML.

        Raises:
            ProviderError: An error was given.
        """
        if self._error:
            raise self._error
        return self._html


def _build_service(
    html: str,
    max_chars: int = 1000,
    tool_max_chars: int = 1000,
    error: ProviderError | None = None,
) -> WebpageService:
    """Build a web page service over fixed HTML.

    Args:
        html: The HTML of every page.
        max_chars: The most text kept from a page.
        tool_max_chars: The most text the tool shows.
        error: Raised by every download instead, if given.

    Returns:
        The service.
    """
    adapter = cast(WebpageAdapter, _FakeWebpages(html, error))
    return WebpageService(adapter, max_chars, tool_max_chars)


def _read_html(html: str, max_chars: int = 1000) -> str:
    """Read fixed HTML as text.

    Args:
        html: The page's HTML.
        max_chars: The most text to keep.

    Returns:
        The page's text.
    """
    return _build_service(html, max_chars).read_text(_URL)


def test_blocks_become_lines() -> None:
    """Each block starts a line, and inline tags stay on it."""
    html = (
        "<html><head><title>Album</title></head><body>"
        "<h1>Fear and Dreams</h1><p>Price: <b>HK$128</b></p>"
        "<ul><li>CD</li><li>LP</li></ul></body></html>"
    )

    assert _read_html(html) == "Album\nFear and Dreams\nPrice: HK$128\nCD\nLP"


def test_hidden_parts_are_dropped() -> None:
    """Scripts, styles and noscript text are not page text."""
    html = (
        "<p>Shown</p><script>let a = '<p>no</p>';</script>"
        "<style>p { color: red }</style><noscript>Turn on JavaScript</noscript>"
        "<p>Also shown</p>"
    )

    assert _read_html(html) == "Shown\nAlso shown"


def test_spaces_and_entities_are_cleaned() -> None:
    """Entities are decoded, and runs of spaces become one."""
    assert _read_html("<p>  Eason   &amp;\n Friends&nbsp;Live </p>") == (
        "Eason & Friends Live"
    )


def test_chinese_text_is_kept() -> None:
    """Text in other scripts comes through as it is."""
    assert _read_html("<div>陳奕迅 <span>演唱會</span></div>") == "陳奕迅 演唱會"


def test_text_is_cut_at_max_chars() -> None:
    """Text past the limit is dropped."""
    assert _read_html("<p>abcdefghij</p>", max_chars=4) == "abcd"


def test_page_without_text_fails() -> None:
    """A page with no text, like one built by JavaScript, is an error."""
    with pytest.raises(ProviderError, match="no text"):
        _read_html("<html><body><script>render()</script></body></html>")


def test_fetch_webpage_tool_returns_the_text() -> None:
    """The tool gives the page's text as one item."""
    [fetch_webpage] = build_webpage_tools(_build_service("<h1>Album</h1><p>HK$128</p>"))

    result = json.loads(fetch_webpage(_URL))

    assert result["error"] is None
    assert result["warnings"] == []
    [page] = result["items"]
    assert (page["source"], page["url"], page["text"]) == (
        "web",
        _URL,
        "Album\nHK$128",
    )


def test_fetch_webpage_cuts_long_text_with_a_warning() -> None:
    """Text past the tool's limit is cut, and the model is told."""
    result = _build_service("<p>abcdefghij</p>", tool_max_chars=4).fetch_webpage(_URL)

    assert result.items[0].text == "abcd"
    assert result.warnings == ["Showing the first 4 of 10 characters."]


def test_fetch_webpage_reports_a_failed_read() -> None:
    """A failed download is an error in the result, not an exception."""
    service = _build_service("", error=ProviderError("web", "HTTP 404"))

    result = service.fetch_webpage(_URL)

    assert result.items == []
    assert result.error == "web failed: HTTP 404"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:6006/",
        "http://localhost:5432/",
        "http://10.1.2.3/admin",
        "http://169.254.169.254/latest/meta-data",
        "file:///etc/passwd",
    ],
)
def test_local_addresses_are_refused(url: str) -> None:
    """Pages on this machine, the local network or other schemes are refused.

    Args:
        url: A URL the model must not read.
    """
    with pytest.raises(ProviderError):
        check_public_host("web", httpx.Request("GET", url))


def test_public_address_is_allowed() -> None:
    """A page on the public internet passes the check."""
    check_public_host("web", httpx.Request("GET", "http://93.184.215.14/"))

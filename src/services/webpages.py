"""Read web pages as plain text."""

import datetime as dt
import re
from html.parser import HTMLParser

from src.adapters.webpage import WebpageAdapter
from src.core.errors import ProviderError
from src.core.schema import ToolResult, Webpage


class WebpageService:
    """Reads the text a person sees on a web page."""

    def __init__(
        self, webpages: WebpageAdapter, max_chars: int, tool_max_chars: int
    ) -> None:
        """Set up the service.

        Args:
            webpages: Downloads the pages.
            max_chars: The most text kept from one page.
            tool_max_chars: The most text fetch_webpage shows the model.
        """
        self._webpages = webpages
        self._max_chars = max_chars
        self._tool_max_chars = tool_max_chars

    def read_text(self, url: str) -> str:
        """Return a page's visible text, one block per line.

        Args:
            url: The page's full URL.

        Returns:
            The text, cut at max_chars.

        Raises:
            ProviderError: The download failed, or the page has no text.
                A page built by JavaScript often has none.
        """
        parser = _TextParser()
        parser.feed(self._webpages.fetch_html(url))
        parser.close()
        text = parser.read_text()[: self._max_chars]
        if not text:
            raise ProviderError(self._webpages.source, "the page has no text")
        return text

    def fetch_webpage(self, url: str) -> ToolResult[Webpage]:
        """Read a page for the model.

        Args:
            url: The page's full URL.

        Returns:
            The page's text, cut at tool_max_chars with a warning, or the
            reason it could not be read.
        """
        try:
            text = self.read_text(url)
        except ProviderError as error:
            return ToolResult(error=str(error))

        shown = text[: self._tool_max_chars]
        warnings = []
        if len(shown) < len(text):
            warnings.append(
                f"Showing the first {len(shown)} of {len(text)} characters."
            )
        page = Webpage(
            source=self._webpages.source,
            url=url,
            fetched_at=dt.datetime.now(dt.UTC),
            text=shown,
        )
        return ToolResult(
            items=[page], sources_used=[self._webpages.source], warnings=warnings
        )


class _TextParser(HTMLParser):
    """Collects a page's visible text, with a line break around each block."""

    def __init__(self) -> None:
        """Start with no text."""
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._hidden_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Note a hidden part starting, or break the line before a block.

        Args:
            tag: The lowercase tag name.
            attrs: The tag's attributes. Ignored.
        """
        if _is_hidden(tag):
            self._hidden_depth += 1
        elif _is_block(tag):
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        """Note a hidden part ending, or break the line after a block.

        Args:
            tag: The lowercase tag name.
        """
        if _is_hidden(tag):
            self._hidden_depth = max(0, self._hidden_depth - 1)
        elif _is_block(tag):
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        """Keep text that is not inside a hidden part.

        A line break in the HTML shows as a space, so only blocks break lines.

        Args:
            data: The text, with entities already decoded.
        """
        if not self._hidden_depth:
            self._parts.append(re.sub(r"\s+", " ", data))

    def read_text(self) -> str:
        """Return the text, with spaces collapsed and blank lines dropped.

        Returns:
            The text.
        """
        lines = (" ".join(line.split()) for line in "".join(self._parts).splitlines())
        return "\n".join(line for line in lines if line)


def _is_hidden(tag: str) -> bool:
    """Say whether a tag's content is never shown, like a script's.

    Args:
        tag: The lowercase tag name.

    Returns:
        True for a hidden tag.
    """
    return tag in {"script", "style", "noscript", "template", "svg"}


def _is_block(tag: str) -> bool:
    """Say whether a tag starts its own line on the page.

    Args:
        tag: The lowercase tag name.

    Returns:
        True for a block tag.
    """
    blocks = (
        "address article aside blockquote br dd div dl dt figcaption figure "
        "footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section "
        "table td th title tr ul"
    )
    return tag in blocks.split()

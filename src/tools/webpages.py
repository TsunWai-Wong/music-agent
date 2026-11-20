"""The tool that reads a web page's full text."""

from collections.abc import Callable

from src.services.webpages import WebpageService


def build_webpage_tools(webpages: WebpageService) -> list[Callable[..., str]]:
    """Build the web page tools.

    Args:
        webpages: The service behind the tools.

    Returns:
        The tools.
    """

    def fetch_webpage(url: str) -> str:
        """Read the text of a web page. Use it when a search snippet is not
        enough, such as for a full article, a lyrics page or a concert list.

        Args:
            url: The page's full URL, such as one from search results.
        """
        return webpages.fetch_webpage(url).model_dump_json()

    return [fetch_webpage]

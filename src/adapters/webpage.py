"""Download public web pages."""

import ipaddress
import socket

import httpx

from src.core.errors import ProviderError
from src.core.http import HttpClient


class WebpageAdapter:
    """Downloads web pages as HTML."""

    def __init__(self, http: HttpClient) -> None:
        """Set up the adapter.

        Args:
            http: The client for the pages. It must not cache them, and it
                should check each request with check_public_host.
        """
        self.source = http.source
        self._http = http

    def fetch_html(self, url: str) -> str:
        """Download one page.

        Args:
            url: The page's full URL.

        Returns:
            The page's HTML.

        Raises:
            ProviderError: The download failed, or the page is not public.
        """
        return self._http.get_text(url)


def check_public_host(source: str, request: httpx.Request) -> None:
    """Refuse a request to a private, local or reserved address.

    The model picks the URLs, so a page could lead it to local services. This
    runs before every request, so a redirect is checked too.

    Args:
        source: The adapter's name, for the error.
        request: The request about to be sent.

    Raises:
        ProviderError: The URL is not http(s), or its host is not public.
    """
    if request.url.scheme not in ("http", "https"):
        raise ProviderError(source, "only http and https pages can be read")
    try:
        found = socket.getaddrinfo(request.url.host, None)
    except (socket.gaierror, UnicodeError):
        raise ProviderError(source, "the host could not be found") from None
    if not all(ipaddress.ip_address(info[4][0]).is_global for info in found):
        raise ProviderError(source, "only public web pages can be read")

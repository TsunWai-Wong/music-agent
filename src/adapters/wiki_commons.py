"""Wikimedia Commons: free photos, found by a text search of file pages."""

import html
import re

from src.core.errors import guard_parsing
from src.core.http import HttpClient, ParamValue
from src.core.schema import Image, JsonObject


class WikiCommonsAdapter:
    """Searches photos on Wikimedia Commons."""

    def __init__(self, http: HttpClient, thumb_width: int) -> None:
        """Set up the adapter.

        Args:
            http: The client for the Commons API.
            thumb_width: The width of each thumbnail, in pixels.
        """
        self.source = http.source
        self._http = http
        self._thumb_width = thumb_width

    def search_images(self, query: str, limit: int) -> list[Image]:
        """Search photos by the words on their file pages.

        Args:
            query: The search text, such as an artist name.
            limit: The maximum number of photos.

        Returns:
            The photos, best match first.

        Raises:
            ProviderError: The call failed or the reply was malformed.
        """
        params: dict[str, ParamValue] = {
            "action": "query",
            "format": "json",
            "formatversion": 2,
            "generator": "search",
            # filetype:bitmap leaves out PDFs, drawings and audio.
            "gsrsearch": f"{query} filetype:bitmap",
            # Namespace 6 holds the file pages.
            "gsrnamespace": 6,
            "gsrlimit": limit,
            "prop": "imageinfo",
            "iiprop": "url|extmetadata",
            "iiurlwidth": self._thumb_width,
            "iiextmetadatafilter": "ImageDescription",
        }
        fetched = self._http.get_json("", params)
        with guard_parsing(self.source):
            # No "query" key means no match. Pages come in any order.
            pages = fetched.data.get("query", {}).get("pages", [])
            images = []
            for page in sorted(pages, key=lambda page: page["index"]):
                if not page.get("imageinfo"):
                    continue
                info = page["imageinfo"][0]
                images.append(
                    Image(
                        source=self.source,
                        url=info["descriptionurl"],
                        fetched_at=fetched.fetched_at,
                        image_url=info["url"],
                        thumbnail_url=info.get("thumburl"),
                        caption=self._read_caption(page["title"], info),
                        match="web",
                    )
                )
            return images

    @staticmethod
    def _read_caption(title: str, info: JsonObject) -> str:
        """Return a photo's description as plain text, or else its file title.

        Args:
            title: The file page's title, such as "File:Eason Chan.jpg".
            info: The photo's imageinfo.

        Returns:
            The caption.
        """
        description = info.get("extmetadata", {}).get("ImageDescription", {})
        text = re.sub(r"<[^>]+>", "", description.get("value", ""))
        return html.unescape(text).strip() or title.removeprefix("File:")

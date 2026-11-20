"""Brave Search API: web, news and image search."""

import datetime as dt
import html
import re

from src.core.errors import guard_parsing
from src.core.http import HttpClient
from src.core.schema import Article, Image, WebResult, parse_datetime


class BraveAdapter:
    """Searches the web, news and images with Brave."""

    def __init__(self, http: HttpClient) -> None:
        """Set up the adapter.

        Args:
            http: The client for the API.
        """
        self.source = http.source
        self._http = http

    def search_web(
        self, query: str, freshness: str | None, limit: int
    ) -> list[WebResult]:
        """Search the web.

        Args:
            query: The search text.
            freshness: One of day, week, month, year. None means any time.
            limit: The maximum number of results.

        Returns:
            The results, in Brave's order.

        Raises:
            ProviderError: The call failed.
        """
        codes = {"day": "pd", "week": "pw", "month": "pm", "year": "py"}
        fetched = self._http.get_json(
            "web/search",
            {"q": query, "count": limit, "freshness": codes.get(freshness or "")},
        )
        with guard_parsing(self._http.source):
            found = []
            for entry in (fetched.data.get("web") or {}).get("results", [])[:limit]:
                published = parse_datetime(entry.get("page_age"))
                found.append(
                    WebResult(
                        source=self._http.source,
                        url=entry["url"],
                        fetched_at=fetched.fetched_at,
                        title=self._clean_text(entry["title"]),
                        snippet=self._clean_text(entry.get("description")),
                        published=published.date() if published else None,
                    )
                )
            return found

    def search_news(
        self, query: str, days: int, language: str, limit: int
    ) -> list[Article]:
        """Search news articles.

        Args:
            query: The search text.
            days: Only articles from the last N days.
            language: A two-letter language code.
            limit: The maximum number of articles.

        Returns:
            The articles that have a publish time.

        Raises:
            ProviderError: The call failed.
        """
        today = dt.datetime.now(dt.UTC).date()
        start = today - dt.timedelta(days=days)
        # Brave rejects "zh". It only has the two Chinese scripts.
        search_lang = {"zh": "zh-hant"}.get(language, language)
        fetched = self._http.get_json(
            "news/search",
            {
                "q": query,
                "count": limit,
                "search_lang": search_lang,
                "freshness": f"{start}to{today}",
            },
        )
        with guard_parsing(self._http.source):
            found = []
            for entry in fetched.data.get("results", [])[:limit]:
                published = parse_datetime(entry.get("page_age"))
                if not published:
                    continue
                meta = entry.get("meta_url") or {}
                found.append(
                    Article(
                        source=self._http.source,
                        url=entry["url"],
                        fetched_at=fetched.fetched_at,
                        title=self._clean_text(entry["title"]),
                        outlet=meta.get("hostname") or "",
                        published=published,
                        snippet=self._clean_text(entry.get("description")) or None,
                    )
                )
            return found

    def search_images(self, query: str, limit: int) -> list[Image]:
        """Search images.

        Args:
            query: The search text.
            limit: The maximum number of images.

        Returns:
            The images that have a link, in Brave's order.

        Raises:
            ProviderError: The call failed.
        """
        fetched = self._http.get_json("images/search", {"q": query, "count": limit})
        with guard_parsing(self._http.source):
            found = []
            for entry in fetched.data.get("results", [])[:limit]:
                image_url = (entry.get("properties") or {}).get("url")
                if not image_url:
                    continue
                found.append(
                    Image(
                        source=self._http.source,
                        url=entry["url"],
                        fetched_at=fetched.fetched_at,
                        image_url=image_url,
                        thumbnail_url=(entry.get("thumbnail") or {}).get("src"),
                        caption=self._clean_text(entry.get("title")),
                        match="web",
                    )
                )
            return found

    @staticmethod
    def _clean_text(text: str | None) -> str:
        """Remove the highlight tags and entities Brave adds to text.

        Args:
            text: The text from Brave.

        Returns:
            The plain text, or an empty string for None.
        """
        return html.unescape(re.sub(r"<[^>]+>", "", text or ""))

"""NewsAPI.org: news. The free plan is for development and is delayed."""

import datetime as dt

from src.core.errors import guard_parsing
from src.core.http import HttpClient
from src.core.schema import Article, parse_datetime


class NewsApiAdapter:
    """Searches NewsAPI articles."""

    def __init__(self, http: HttpClient) -> None:
        """Set up the adapter.

        Args:
            http: The client for the API.
        """
        self.source = http.source
        self._http = http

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
            The most relevant articles. The service sorts them by date.

        Raises:
            ProviderError: The call failed.
        """
        start = dt.datetime.now(dt.UTC).date() - dt.timedelta(days=days)
        fetched = self._http.get_json(
            "everything",
            {
                "q": query,
                "from": start.isoformat(),
                "language": language,
                "pageSize": limit,
                "sortBy": "relevancy",
            },
        )
        with guard_parsing(self._http.source):
            found = []
            for entry in fetched.data["articles"]:
                published = parse_datetime(entry.get("publishedAt"))
                # NewsAPI blanks taken-down articles to "[Removed]".
                if not published or entry.get("title") == "[Removed]":
                    continue
                found.append(
                    Article(
                        source=self._http.source,
                        url=entry["url"],
                        fetched_at=fetched.fetched_at,
                        title=entry["title"],
                        outlet=(entry.get("source") or {}).get("name") or "",
                        published=published,
                        snippet=entry.get("description"),
                    )
                )
            return found

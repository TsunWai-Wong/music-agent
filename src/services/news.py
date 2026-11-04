"""Search music news and the web."""

from concurrent.futures import ThreadPoolExecutor

from src.adapters.brave import BraveAdapter
from src.adapters.newsapi import NewsApiAdapter
from src.config import Settings
from src.core.schema import Article, ToolResult, WebResult
from src.services.common import (
    build_result,
    dedupe_items,
    fetch_items,
    pick_limit,
    try_fetch,
)


class NewsService:
    """Answers questions that need recent or general web sources."""

    def __init__(
        self, brave: BraveAdapter, newsapi: NewsApiAdapter, settings: Settings
    ) -> None:
        """Set up the service.

        Args:
            brave: The web and news adapter.
            newsapi: The news adapter.
            settings: The application settings.
        """
        self._brave = brave
        self._newsapi = newsapi
        self._settings = settings

    def search_news(
        self,
        query: str,
        days: int | None = None,
        language: str | None = None,
        limit: int | None = None,
    ) -> ToolResult[Article]:
        """Search news from both sources at once.

        Args:
            query: The topic, artist or event.
            days: Only articles from the last N days.
            language: A two-letter language code.
            limit: The maximum number of articles.

        Returns:
            The articles, newest first. If one source fails, the other's
            articles come with a warning.
        """
        size = pick_limit(
            limit, self._settings.news_limit, self._settings.result_limit_max
        )
        since = max(1, days or self._settings.news_days)
        lang = language or self._settings.news_language
        with ThreadPoolExecutor(max_workers=2) as pool:
            brave_job = pool.submit(
                try_fetch,
                self._brave.source,
                lambda: self._brave.search_news(query, since, lang, size),
            )
            newsapi_job = pool.submit(
                try_fetch,
                self._newsapi.source,
                lambda: self._newsapi.search_news(query, since, lang, size),
            )
        brave, newsapi = brave_job.result(), newsapi_job.result()
        return build_result(
            self._merge_articles([*brave.items, *newsapi.items])[:size],
            [brave, newsapi],
        )

    def search_web(
        self,
        query: str,
        freshness: str | None = None,
        limit: int | None = None,
    ) -> ToolResult[WebResult]:
        """Search the web.

        Args:
            query: The search text.
            freshness: One of day, week, month, year. None means any time.
            limit: The maximum number of results.

        Returns:
            The results, in Brave's order.
        """
        size = pick_limit(
            limit, self._settings.web_limit, self._settings.result_limit_max
        )
        return fetch_items(
            self._brave.source,
            lambda: self._brave.search_web(query, freshness, size),
        )

    def _merge_articles(self, articles: list[Article]) -> list[Article]:
        """Sort by recency then source trust, then drop repeats by URL and title."""
        trust = self._settings.news_source_trust
        ordered = sorted(
            articles,
            key=lambda article: (article.published, trust.get(article.source, 0)),
            reverse=True,
        )
        unique_urls = dedupe_items(ordered, lambda article: article.url)
        return dedupe_items(unique_urls, lambda article: article.title.casefold())

"""Search music news and the web."""

import re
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


def _count_matches(query_words: set[str], text: str | None) -> int:
    """Count the query words found in a text.

    English words must match whole, so "live" doesn't match "alive". Other
    words match anywhere, because Chinese has no spaces between words.

    Args:
        query_words: The lowercase words of the query.
        text: The text to search.

    Returns:
        How many of the words were found.
    """
    lowered = (text or "").casefold()
    english = set(re.findall(r"[a-z0-9]+", lowered))
    return sum(word in (english if word.isascii() else lowered) for word in query_words)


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
            The articles: most query words in the title, then in the snippet,
            then newest. If one source fails, the other's articles come with a
            warning.
        """
        size = pick_limit(
            limit, self._settings.news_limit, self._settings.result_limit_max
        )
        since = max(1, days or self._settings.news_days)
        lang = language or self._settings.news_language
        fetch_size = self._settings.news_fetch_size
        with ThreadPoolExecutor(max_workers=2) as pool:
            brave_job = pool.submit(
                try_fetch,
                self._brave.source,
                lambda: self._brave.search_news(query, since, lang, fetch_size),
            )
            newsapi_job = pool.submit(
                try_fetch,
                self._newsapi.source,
                lambda: self._newsapi.search_news(query, since, lang, fetch_size),
            )
        brave, newsapi = brave_job.result(), newsapi_job.result()
        return build_result(
            self._merge_articles([*brave.items, *newsapi.items], query)[:size],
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

    def _merge_articles(self, articles: list[Article], query: str) -> list[Article]:
        """Rank articles for the query, then drop repeats by URL and title."""
        words = set(re.findall(r"\w+", query.casefold()))
        trust = self._settings.news_source_trust
        ordered = sorted(
            articles,
            key=lambda article: (
                _count_matches(words, article.title),
                _count_matches(words, article.snippet),
                article.published,
                trust.get(article.source, 0),
            ),
            reverse=True,
        )
        unique_urls = dedupe_items(ordered, lambda article: article.url)
        return dedupe_items(unique_urls, lambda article: article.title.casefold())

"""Tools that search news and the web."""

from collections.abc import Callable

from src.services.news import NewsService


def build_news_web_tools(news: NewsService) -> list[Callable[..., str]]:
    """Build the news and web tools.

    Args:
        news: The service behind the tools.

    Returns:
        The tools.
    """

    def search_news(
        query: str,
        days: int | None = None,
        language: str | None = None,
        limit: int | None = None,
    ) -> str:
        """Search recent music news.

        Args:
            query: Topic, artist or event.
            days: Only articles from the last N days.
            language: Two-letter language code, such as en.
            limit: Maximum number of articles.
        """
        return news.search_news(query, days, language, limit).model_dump_json()

    def web_search(
        query: str,
        freshness: str | None = None,
        limit: int | None = None,
    ) -> str:
        """General web search. Use when no other tool fits:
        official charts, lyrics, facts, missing data.

        Args:
            query: Search text.
            freshness: One of day, week, month, year. Empty means any time.
            limit: Maximum number of results.
        """
        return news.search_web(query, freshness, limit).model_dump_json()

    return [search_news, web_search]

"""Read listener charts."""

from src.adapters.lastfm import LastfmAdapter
from src.config import Settings
from src.core.schema import ChartEntry, ToolResult
from src.services.common import fetch_items, pick_limit


class ChartService:
    """Answers questions about what people are listening to."""

    def __init__(self, lastfm: LastfmAdapter, settings: Settings) -> None:
        """Set up the service.

        Args:
            lastfm: The chart adapter.
            settings: The application settings.
        """
        self._lastfm = lastfm
        self._settings = settings

    def get_chart(
        self,
        scope: str | None = None,
        target: str | None = None,
        kind: str | None = None,
        limit: int | None = None,
    ) -> ToolResult[ChartEntry]:
        """Read a Last.fm chart.

        Args:
            scope: One of global, country, artist.
            target: The country or artist name. Needed unless scope is global.
            kind: One of tracks, artists.
            limit: The maximum number of entries.

        Returns:
            The entries, in chart order.
        """
        size = pick_limit(
            limit, self._settings.chart_limit, self._settings.result_limit_max
        )
        return fetch_items(
            self._lastfm.source,
            lambda: self._lastfm.get_chart(
                scope or self._settings.chart_scope,
                target,
                kind or self._settings.chart_kind,
                size,
            ),
        )

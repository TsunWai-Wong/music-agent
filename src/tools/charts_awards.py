"""Tools that read charts and awards."""

from collections.abc import Callable

from src.services.awards import AwardService
from src.services.charts import ChartService


def build_chart_award_tools(
    charts: ChartService, awards: AwardService
) -> list[Callable[..., str]]:
    """Build the chart and award tools.

    Args:
        charts: The service behind get_chart.
        awards: The service behind get_awards.

    Returns:
        The tools.
    """

    def get_chart(
        scope: str | None = None,
        target: str | None = None,
        kind: str | None = None,
        limit: int | None = None,
    ) -> str:
        """Get Last.fm charts. These are Last.fm listener charts, not Billboard.
        For Billboard or other official charts, use web_search.

        Args:
            scope: One of global, country, artist.
            target: Country name or artist name. Needed unless scope is global.
            kind: One of tracks, artists. Artists is only for global and country.
            limit: Maximum number of entries.
        """
        return charts.get_chart(scope, target, kind, limit).model_dump_json()

    def get_awards(
        subject: str,
        mbid: str | None = None,
        subject_type: str | None = None,
        artist: str | None = None,
    ) -> str:
        """Get awards and nominations for an artist or a work. Often incomplete.

        Args:
            subject: Artist or work name.
            mbid: MusicBrainz ID from search_music. Gives the best match.
            subject_type: One of artist, recording, release. Set it with an mbid.
            artist: Performer of a song or album. Narrows the search.
        """
        return awards.get_awards(subject, mbid, subject_type, artist).model_dump_json()

    return [get_chart, get_awards]

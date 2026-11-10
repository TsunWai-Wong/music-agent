"""Tools that find live performances and covers."""

from collections.abc import Callable

from src.services.performances import PerformanceService


def build_performance_tools(
    performances: PerformanceService,
) -> list[Callable[..., str]]:
    """Build the performance tools.

    Args:
        performances: The service behind the tools.

    Returns:
        The tools.
    """

    def find_live(
        artist: str,
        title: str | None = None,
        year: int | None = None,
        limit: int | None = None,
    ) -> str:
        """Find live performance videos of an artist or song.
        Returns only videos that look live and name the song.

        Args:
            artist: Artist name.
            title: Song title, as the artist writes it. Leave empty for any song.
            year: Year of the performance.
            limit: Maximum number of videos.
        """
        return performances.find_live(artist, title, year, limit).model_dump_json()

    def find_covers(
        title: str,
        artist: str | None = None,
        limit: int | None = None,
    ) -> str:
        """Find cover versions of a song: released covers, then YouTube uploads.

        Args:
            title: Song title.
            artist: Original artist. Needed to find the right song.
            limit: Maximum number of covers.
        """
        return performances.find_covers(title, artist, limit).model_dump_json()

    return [find_live, find_covers]

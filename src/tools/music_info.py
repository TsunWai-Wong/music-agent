"""Tools that find music and read its credits."""

from collections.abc import Callable

from src.services.catalog import CatalogService


def build_music_info_tools(catalog: CatalogService) -> list[Callable[..., str]]:
    """Build the music info tools.

    Args:
        catalog: The service behind the tools.

    Returns:
        The tools.
    """

    def search_music(
        query: str,
        type: str | None = None,
        artist: str | None = None,
        limit: int | None = None,
    ) -> str:
        """Find an artist, song or release. Returns IDs.
        Call this first when you need an mbid.

        Args:
            query: Name to search for.
            type: One of artist, recording, release.
            artist: Artist name. Narrows a song or release search.
            limit: Maximum number of matches.
        """
        return catalog.search_music(query, type, artist, limit).model_dump_json()

    def get_credits(mbid: str) -> str:
        """Get who wrote, produced, mixed or played on a song. Often incomplete.

        Args:
            mbid: Recording ID from search_music.
        """
        return catalog.get_credits(mbid).model_dump_json()

    return [search_music, get_credits]

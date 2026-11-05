"""Find music and read its credits."""

from src.adapters.musicbrainz import MusicBrainzAdapter
from src.config import Settings
from src.core.schema import Credit, MusicMatch, ToolResult
from src.services.common import dedupe_items, fetch_items, pick_limit


class CatalogService:
    """Answers questions about what exists and who made it."""

    def __init__(self, musicbrainz: MusicBrainzAdapter, settings: Settings) -> None:
        """Set up the service.

        Args:
            musicbrainz: The catalog adapter.
            settings: The application settings.
        """
        self._musicbrainz = musicbrainz
        self._settings = settings

    def search_music(
        self,
        query: str,
        type: str | None = None,
        artist: str | None = None,
        limit: int | None = None,
    ) -> ToolResult[MusicMatch]:
        """Find an artist, recording or release.

        Args:
            query: The name to search for.
            type: One of artist, recording, release.
            artist: Narrows a recording or release search.
            limit: The maximum number of matches.

        Returns:
            The matches, best first.
        """
        size = pick_limit(
            limit, self._settings.search_music_limit, self._settings.result_limit_max
        )
        return fetch_items(
            self._musicbrainz.source,
            lambda: self._musicbrainz.search_music(
                query, type or self._settings.search_music_type, artist, size
            ),
            empty_note="No matches. Try another spelling, the name in its "
            "original script, or web_search.",
        )

    def get_credits(self, mbid: str) -> ToolResult[Credit]:
        """Read who wrote, produced, mixed or played on a recording.

        Args:
            mbid: The recording's ID.

        Returns:
            The credits. A person with two instruments keeps both.
        """
        return fetch_items(
            self._musicbrainz.source,
            lambda: dedupe_items(
                self._musicbrainz.get_credits(mbid),
                lambda credit: (credit.person, credit.role, credit.instrument),
            ),
        )

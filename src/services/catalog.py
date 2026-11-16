"""Find music and read its credits."""

from src.adapters.musicbrainz import MusicBrainzAdapter
from src.config import Settings
from src.core.errors import ProviderError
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
        try:
            found = self._musicbrainz.get_credits(
                mbid, self._settings.credits_max_recordings
            )
        except ProviderError as exc:
            return ToolResult(error=str(exc))

        notes: list[str] = []
        if found.borrowed_from:
            notes.append(
                "This recording has no credits of its own. Credits other than "
                "artist and writers come from the same artist's recording at "
                f"{found.borrowed_from}."
            )
        notes.append(
            "MusicBrainz credits are often incomplete. If a role is missing, "
            "use web_search."
        )
        return ToolResult(
            items=dedupe_items(
                found.credits,
                lambda credit: (credit.person, credit.role, credit.instrument),
            ),
            sources_used=[self._musicbrainz.source],
            warnings=notes,
        )

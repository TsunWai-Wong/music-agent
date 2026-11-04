"""Read awards and nominations."""

from src.adapters.wikidata import WikidataAdapter
from src.core.schema import Award, ToolResult
from src.services.common import Attempt, build_result, try_fetch


class AwardService:
    """Answers questions about awards."""

    def __init__(self, wikidata: WikidataAdapter) -> None:
        """Set up the service.

        Args:
            wikidata: The awards adapter.
        """
        self._wikidata = wikidata

    def get_awards(
        self,
        subject: str,
        mbid: str | None = None,
        subject_type: str | None = None,
    ) -> ToolResult[Award]:
        """Read awards, trying the exact ID first and then the name.

        Args:
            subject: The artist or work name.
            mbid: A MusicBrainz ID, which gives the best match.
            subject_type: One of artist, recording, release.

        Returns:
            The awards and nominations.
        """
        source = self._wikidata.source
        attempts: list[Attempt[Award]] = []
        if mbid:
            attempts.append(
                try_fetch(source, lambda: self._wikidata.find_awards_by_mbid(mbid))
            )
        if not attempts or not attempts[0].items:
            attempts.append(
                try_fetch(
                    source,
                    lambda: self._wikidata.find_awards_by_name(subject, subject_type),
                )
            )
        return build_result(
            attempts[-1].items, attempts, empty_note="No Wikidata data. Try web_search."
        )

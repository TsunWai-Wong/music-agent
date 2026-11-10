"""Read awards and nominations."""

from src.adapters.musicbrainz import MusicBrainzAdapter
from src.adapters.wikidata import WikidataAdapter
from src.core.schema import Award, ToolResult
from src.services.common import Attempt, build_result, try_fetch


class AwardService:
    """Answers questions about awards."""

    def __init__(
        self, wikidata: WikidataAdapter, musicbrainz: MusicBrainzAdapter
    ) -> None:
        """Set up the service.

        Args:
            wikidata: The awards adapter.
            musicbrainz: Links a release to its album on Wikidata.
        """
        self._wikidata = wikidata
        self._musicbrainz = musicbrainz

    def get_awards(
        self,
        subject: str,
        mbid: str | None = None,
        subject_type: str | None = None,
        artist: str | None = None,
    ) -> ToolResult[Award]:
        """Read awards, trying the exact ID, then the album link, then the name.

        Args:
            subject: The artist or work name.
            mbid: A MusicBrainz ID, which gives the best match.
            subject_type: One of artist, recording, release.
            artist: The performer of a work. Narrows the name search.

        Returns:
            The awards and nominations.
        """
        source = self._wikidata.source
        attempts: list[Attempt[Award]] = []
        if mbid:
            attempts.append(
                try_fetch(source, lambda: self._wikidata.find_awards_by_mbid(mbid))
            )
        # Wikidata rarely stores release IDs, but MusicBrainz links the album.
        if mbid and subject_type == "release" and not attempts[-1].items:
            attempts.append(
                try_fetch(
                    source,
                    lambda: self._wikidata.find_awards_by_qids(
                        self._musicbrainz.get_album_wikidata_ids(mbid)
                    ),
                )
            )
        if not attempts or not attempts[-1].items:
            attempts.append(
                try_fetch(
                    source,
                    lambda: self._wikidata.find_awards_by_name(
                        subject, subject_type, artist
                    ),
                )
            )
        result = build_result(
            attempts[-1].items, attempts, empty_note="No Wikidata data. Try web_search."
        )
        if result.items:
            result.warnings.append(
                "Wikidata awards are often incomplete. For totals or a missing "
                "award, use web_search."
            )
        return result

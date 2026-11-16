"""MusicBrainz: find artists, recordings and releases, and read credits."""

import re
from dataclasses import dataclass

from src.core.cache import Fetched
from src.core.errors import ProviderError, check_mbid, guard_parsing
from src.core.http import HttpClient
from src.core.schema import Cover, Credit, Ids, JsonObject, MusicMatch, parse_year


@dataclass(frozen=True)
class RecordingCredits:
    """A recording's credits.

    Attributes:
        credits: The credits.
        borrowed_from: The page of another recording that gave the credits
            beyond artist and writers, or None.
    """

    credits: list[Credit]
    borrowed_from: str | None = None


class MusicBrainzAdapter:
    """Reads the MusicBrainz web service."""

    def __init__(self, http: HttpClient, web_url: str, page_size: int) -> None:
        """Set up the adapter.

        Args:
            http: The client for the API.
            web_url: The start of MusicBrainz page links.
            page_size: Recordings read per browse call, at most 100.
        """
        self.source = http.source
        self._http = http
        self._web_url = web_url.rstrip("/")
        self._page_size = page_size

    def search_music(
        self, query: str, type: str, artist: str | None, limit: int
    ) -> list[MusicMatch]:
        """Search for an entity.

        Args:
            query: The name to search for.
            type: One of artist, recording, release.
            artist: Narrows a recording or release search.
            limit: The maximum number of matches.

        Returns:
            The matches, best first.

        Raises:
            ProviderError: The type is unknown or the call failed.
        """
        if type not in ("artist", "recording", "release"):
            raise ProviderError(self._http.source, f"unknown type: {type}")
        name_query = self._build_name_query(type, query)
        if not artist or type == "artist":
            return self._run_search(type, name_query, limit)

        artist_name = self._escape_text(artist)
        matches = self._run_search(
            type, f'{name_query} AND artist:"{artist_name}"', limit
        )
        if matches:
            return matches
        # Works don't index artist aliases, so "Eason Chan" needs the artist's ID.
        artists = self._run_search(
            "artist", self._build_name_query("artist", artist), 1
        )
        if not artists:
            return []
        return self._run_search(
            type, f"{name_query} AND arid:{artists[0].ids.mbid}", limit
        )

    def get_credits(self, mbid: str, max_recordings: int) -> RecordingCredits:
        """Read who performed on, wrote or produced a recording.

        A recording with no credits of its own borrows them from the same
        artist's best credited recording of the song.

        Args:
            mbid: The recording's ID.
            max_recordings: The most recordings of the song to look through.

        Returns:
            The credits. The same person can appear once per role.

        Raises:
            ProviderError: The ID is invalid or a call failed.
        """
        mbid = check_mbid(self._http.source, mbid)
        fetched = self._read_recording(mbid)
        url = f"{self._web_url}/recording/{mbid}"
        with guard_parsing(self._http.source):
            data = fetched.data
            artists = [
                self._make_credit(entry["name"], "artist", None, url, fetched)
                for entry in data.get("artist-credit", [])
            ]
            works = [
                rel["work"] for rel in data.get("relations", []) if rel.get("work")
            ]
            writers = [
                credit
                for work in works
                for credit in self._map_relations(work, url, fetched)
            ]
            own = self._map_relations(data, url, fetched)
            if own or len(works) != 1:
                return RecordingCredits(artists + own + writers)
            artist_ids = self._read_artist_ids(data)

        borrowed = self._borrow_credits(works[0]["id"], artist_ids, max_recordings)
        if not borrowed:
            return RecordingCredits(artists + writers)
        return RecordingCredits(artists + borrowed + writers, borrowed[0].url)

    def find_covers(
        self, title: str, artist: str | None, max_recordings: int, checks: int
    ) -> list[Cover]:
        """Find released covers of a song, oldest first.

        The song is reached through its top recordings, because a song search
        knows only the writers, not the performers.

        Args:
            title: The song title.
            artist: The original artist.
            max_recordings: The most recordings of the song to look through.
            checks: How many top recordings to check for a link to the song.

        Returns:
            Recordings marked as covers, one per artist. The original artist's
            own recordings are left out, even if marked.

        Raises:
            ProviderError: A call failed.
        """
        work_id = self._find_work(title, artist, checks)
        if not work_id:
            return []
        original = artist.casefold() if artist else None
        found: list[Cover] = []
        for recording, fetched in self._browse_recordings(work_id, max_recordings):
            with guard_parsing(self._http.source):
                attributes = [
                    attribute
                    for relation in recording.get("relations", [])
                    if (relation.get("work") or {}).get("id") == work_id
                    for attribute in relation.get("attributes") or []
                ]
                performer = self._join_artists(recording)
                if "cover" not in attributes or performer.casefold() == original:
                    continue
                found.append(
                    Cover(
                        source=self._http.source,
                        url=f"{self._web_url}/recording/{recording['id']}",
                        fetched_at=fetched.fetched_at,
                        title=recording["title"],
                        artist=performer,
                        year=parse_year(recording.get("first-release-date")),
                    )
                )
        found.sort(key=lambda cover: (cover.year is None, cover.year or 0))
        oldest: dict[str, Cover] = {}
        for cover in found:
            oldest.setdefault(cover.artist.casefold(), cover)
        return list(oldest.values())

    def get_album_wikidata_ids(self, mbid: str) -> list[str]:
        """Read the Wikidata IDs that MusicBrainz links to a release's album.

        Args:
            mbid: The release's ID.

        Returns:
            Wikidata item IDs, such as "Q155169".

        Raises:
            ProviderError: The ID is invalid or the call failed.
        """
        mbid = check_mbid(self._http.source, mbid)
        fetched = self._http.get_json(
            f"release/{mbid}",
            {"inc": "release-groups release-group-level-rels url-rels", "fmt": "json"},
        )
        with guard_parsing(self._http.source):
            return [
                relation["url"]["resource"].rstrip("/").rsplit("/", 1)[-1]
                for relation in fetched.data["release-group"].get("relations", [])
                if relation["type"] == "wikidata"
            ]

    def _run_search(self, type: str, query: str, limit: int) -> list[MusicMatch]:
        """Run one search query and map its results."""
        fetched = self._http.get_json(
            type, {"query": query, "limit": limit, "fmt": "json"}
        )
        with guard_parsing(self._http.source):
            return [
                self._map_match(entry, type, fetched)
                for entry in fetched.data[f"{type}s"]
            ]

    def _build_name_query(self, type: str, name: str) -> str:
        """Build a query that matches a main name or an alias."""
        escaped = self._escape_text(name)
        return f'({type}:"{escaped}" OR alias:"{escaped}")'

    def _map_match(self, entry: JsonObject, type: str, fetched: Fetched) -> MusicMatch:
        """Map one search result to the schema."""
        match type:
            case "artist":
                name = entry["name"]
                date = (entry.get("life-span") or {}).get("begin")
            case "recording":
                name = entry["title"]
                date = entry.get("first-release-date")
            case _:
                name = entry["title"]
                date = entry.get("date")
        return MusicMatch(
            source=self._http.source,
            url=f"{self._web_url}/{type}/{entry['id']}",
            fetched_at=fetched.fetched_at,
            ids=Ids(mbid=entry["id"]),
            type=type,
            name=name,
            artist=self._join_artists(entry) or None,
            year=parse_year(date),
            match_score=entry["score"],
        )

    def _borrow_credits(
        self, work_id: str, artist_ids: set[str], max_recordings: int
    ) -> list[Credit]:
        """Take the credits of the song's best credited plain recording.

        Only recordings by the same artists count. Live versions, mixes and
        other variants have a disambiguation, so they are skipped.
        """
        best: list[Credit] = []
        for recording, fetched in self._browse_recordings(work_id, max_recordings):
            with guard_parsing(self._http.source):
                if (
                    recording.get("disambiguation")
                    or recording.get("video")
                    or self._read_artist_ids(recording) != artist_ids
                ):
                    continue
                url = f"{self._web_url}/recording/{recording['id']}"
                credits = self._map_relations(recording, url, fetched)
            if len(credits) > len(best):
                best = credits
        return best

    def _find_work(self, title: str, artist: str | None, checks: int) -> str | None:
        """Find a song's ID through its top recordings."""
        for match in self.search_music(title, "recording", artist, checks):
            if not match.ids.mbid:
                continue
            fetched = self._read_recording(match.ids.mbid)
            with guard_parsing(self._http.source):
                for relation in fetched.data.get("relations", []):
                    if relation.get("work"):
                        return relation["work"]["id"]
        return None

    def _read_recording(self, mbid: str) -> Fetched:
        """Read a recording with its artists, credits and songs."""
        return self._http.get_json(
            f"recording/{mbid}",
            {
                "inc": "artist-credits artist-rels work-rels work-level-rels",
                "fmt": "json",
            },
        )

    def _browse_recordings(
        self, work_id: str, max_recordings: int
    ) -> list[tuple[JsonObject, Fetched]]:
        """Read a song's recordings, page by page, with the page each came in."""
        found: list[tuple[JsonObject, Fetched]] = []
        total = max_recordings
        while len(found) < min(total, max_recordings):
            fetched = self._http.get_json(
                "recording",
                {
                    "work": work_id,
                    "inc": "artist-credits artist-rels work-rels",
                    "limit": min(self._page_size, max_recordings - len(found)),
                    "offset": len(found),
                    "fmt": "json",
                },
            )
            with guard_parsing(self._http.source):
                total = fetched.data["recording-count"]
                page = fetched.data["recordings"]
            if not page:
                break
            found.extend((recording, fetched) for recording in page)
        return found

    def _map_relations(
        self, entity: JsonObject, url: str, fetched: Fetched
    ) -> list[Credit]:
        """Map an entity's relations to credits. Relations to non-artists give none."""
        found: list[Credit] = []
        for relation in entity.get("relations", []):
            artist = relation.get("artist")
            if not artist:
                continue
            role = relation["type"]
            attributes = ", ".join(relation.get("attributes") or [])
            instrument = attributes if role in ("instrument", "vocal") else ""
            found.append(
                self._make_credit(artist["name"], role, instrument, url, fetched)
            )
        return found

    @staticmethod
    def _join_artists(entity: JsonObject) -> str:
        """Join an entity's credited artists, as in "Queen & David Bowie"."""
        return "".join(
            f"{credit['name']}{credit.get('joinphrase', '')}"
            for credit in entity.get("artist-credit") or []
        )

    @staticmethod
    def _read_artist_ids(entity: JsonObject) -> set[str]:
        """Read the IDs of the artists credited on a recording."""
        return {entry["artist"]["id"] for entry in entity.get("artist-credit", [])}

    def _make_credit(
        self,
        person: str,
        role: str,
        instrument: str | None,
        url: str,
        fetched: Fetched,
    ) -> Credit:
        """Build one credit."""
        return Credit(
            source=self._http.source,
            url=url,
            fetched_at=fetched.fetched_at,
            person=person,
            role=role,
            instrument=instrument or None,
        )

    @staticmethod
    def _escape_text(text: str) -> str:
        """Escape text for a quoted Lucene phrase."""
        return re.sub(r'(["\\])', r"\\\1", text)

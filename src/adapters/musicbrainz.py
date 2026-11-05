"""MusicBrainz: find artists, recordings and releases, and read credits."""

import re

from src.core.cache import Fetched
from src.core.errors import ProviderError, check_mbid, guard_parsing
from src.core.http import HttpClient
from src.core.schema import Credit, Ids, JsonObject, MusicMatch, parse_year


class MusicBrainzAdapter:
    """Reads the MusicBrainz web service."""

    def __init__(self, http: HttpClient, web_url: str) -> None:
        """Set up the adapter.

        Args:
            http: The client for the API.
            web_url: The start of MusicBrainz page links.
        """
        self.source = http.source
        self._http = http
        self._web_url = web_url.rstrip("/")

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

    def get_credits(self, mbid: str) -> list[Credit]:
        """Read who performed on, wrote or produced a recording.

        Args:
            mbid: The recording's ID.

        Returns:
            The credits. The same person can appear once per role.

        Raises:
            ProviderError: The ID is invalid or the call failed.
        """
        mbid = check_mbid(self._http.source, mbid)
        fetched = self._http.get_json(
            f"recording/{mbid}",
            {
                "inc": "artist-credits artist-rels work-rels work-level-rels",
                "fmt": "json",
            },
        )
        url = f"{self._web_url}/recording/{mbid}"
        with guard_parsing(self._http.source):
            found = [
                self._make_credit(entry["name"], "artist", None, url, fetched)
                for entry in fetched.data.get("artist-credit", [])
            ]
            for relation in fetched.data.get("relations", []):
                found.extend(self._map_relation(relation, url, fetched))
                work = relation.get("work") or {}
                for work_relation in work.get("relations", []):
                    found.extend(self._map_relation(work_relation, url, fetched))
            return found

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
        credits = entry.get("artist-credit") or []
        return MusicMatch(
            source=self._http.source,
            url=f"{self._web_url}/{type}/{entry['id']}",
            fetched_at=fetched.fetched_at,
            ids=Ids(mbid=entry["id"]),
            type=type,
            name=name,
            artist="".join(
                f"{credit['name']}{credit.get('joinphrase', '')}" for credit in credits
            )
            or None,
            year=parse_year(date),
            match_score=entry["score"],
        )

    def _map_relation(
        self, relation: JsonObject, url: str, fetched: Fetched
    ) -> list[Credit]:
        """Map a relation to a credit. Relations to non-artists give none."""
        artist = relation.get("artist")
        if not artist:
            return []
        role = relation["type"]
        attributes = ", ".join(relation.get("attributes") or [])
        instrument = attributes if role in ("instrument", "vocal") else ""
        return [self._make_credit(artist["name"], role, instrument, url, fetched)]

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

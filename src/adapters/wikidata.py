"""Wikidata: awards and nominations, read with SPARQL."""

import json
import re

from src.core.errors import ProviderError, check_mbid, guard_parsing
from src.core.http import HttpClient
from src.core.schema import Award, JsonObject, parse_year


class WikidataAdapter:
    """Reads awards from the Wikidata query service."""

    def __init__(self, http: HttpClient, language: str) -> None:
        """Set up the adapter.

        Args:
            http: The client for the query service.
            language: The language of labels and of name matching.
        """
        self.source = http.source
        self._http = http
        self._language = language

    def find_awards_by_mbid(self, mbid: str) -> list[Award]:
        """Read awards of the entity with a MusicBrainz ID.

        Args:
            mbid: An artist, recording, release group or release ID.

        Returns:
            The awards and nominations.

        Raises:
            ProviderError: The ID is invalid or the call failed.
        """
        mbid = check_mbid(self._http.source, mbid)
        # P434 artist, P4404 recording, P436 release group, P5813 release.
        match = f"""
          VALUES ?idProperty {{ wdt:P434 wdt:P4404 wdt:P436 wdt:P5813 }}
          ?item ?idProperty {json.dumps(mbid)} ."""
        return self._run_query(match)

    def find_awards_by_qids(self, qids: list[str]) -> list[Award]:
        """Read awards of Wikidata items.

        Args:
            qids: Item IDs, such as "Q155169".

        Returns:
            The awards and nominations.

        Raises:
            ProviderError: An ID is invalid or the call failed.
        """
        if not qids:
            return []
        if not all(re.fullmatch(r"Q\d+", qid) for qid in qids):
            raise ProviderError(self._http.source, "invalid Wikidata ID")
        values = " ".join(f"wd:{qid}" for qid in qids)
        return self._run_query(f"VALUES ?item {{ {values} }}")

    def find_awards_by_name(
        self, name: str, subject_type: str | None, artist: str | None
    ) -> list[Award]:
        """Read awards of the music entities with an exact name.

        Args:
            name: The artist or work name.
            subject_type: One of artist, recording, release. None tries all.
            artist: Keeps only works this artist performed.

        Returns:
            The awards and nominations. Entities that share the name are mixed.

        Raises:
            ProviderError: The call failed.
        """
        # P434 has an artist ID. Q2188189 musical work. Q482994 album.
        kinds = {
            "artist": "{ ?item wdt:P434 [] . }",
            "recording": "{ ?item wdt:P31/wdt:P279* wd:Q2188189 . }",
            "release": "{ ?item wdt:P31/wdt:P279* wd:Q482994 . }",
        }
        kind = kinds.get(subject_type or "", " UNION ".join(kinds.values()))
        performer = ""
        if artist and subject_type != "artist":
            # P175 performer.
            performer = (
                f"VALUES ?artistName {{ {self._list_names(artist)} }} "
                "?item wdt:P175 ?performer . "
                "?performer rdfs:label|skos:altLabel ?artistName ."
            )
        # The planner would read every song or album before the name, which
        # can take over 30 seconds. Without it, the query runs as written.
        return self._run_query(
            'hint:Query hint:optimizer "None" . '
            f"VALUES ?name {{ {self._list_names(name)} }} "
            f"?item rdfs:label ?name . {kind} {performer}"
        )

    def _run_query(self, match: str) -> list[Award]:
        """Run the awards query for the items that `match` selects."""
        # P166 award received, P1411 nominated for, P585 date, P1686 for work.
        query = f"""
        SELECT DISTINCT ?item ?itemLabel ?itemDescription ?awardLabel ?result
          ?date ?workLabel WHERE {{
          {match}
          {{ ?item p:P166 ?statement . ?statement ps:P166 ?award .
             BIND("won" AS ?result) }}
          UNION
          {{ ?item p:P1411 ?statement . ?statement ps:P1411 ?award .
             BIND("nominated" AS ?result) }}
          OPTIONAL {{ ?statement pq:P585 ?date . }}
          OPTIONAL {{ ?statement pq:P1686 ?work . }}
          SERVICE wikibase:label {{
            bd:serviceParam wikibase:language "{self._language},mul" .
          }}
        }}"""
        fetched = self._http.get_json("", {"query": query, "format": "json"})
        with guard_parsing(self._http.source):
            found = []
            for row in fetched.data["results"]["bindings"]:
                award = self._read_value(row, "awardLabel")
                # The label service falls back to the bare ID, as in "Q123".
                if not award or re.fullmatch(r"Q\d+", award):
                    continue
                found.append(
                    Award(
                        source=self._http.source,
                        url=self._read_value(row, "item") or "",
                        fetched_at=fetched.fetched_at,
                        subject=self._describe_item(row),
                        award=award,
                        year=parse_year(self._read_value(row, "date")),
                        result=self._read_value(row, "result") or "",
                        work=self._read_value(row, "workLabel"),
                    )
                )
            return found

    def _list_names(self, text: str) -> str:
        """List the text as a label in the label language and in "mul".

        Wikidata keeps many names only in "mul", which covers all languages.
        """
        literal = json.dumps(text, ensure_ascii=False)
        return f"{literal}@{self._language} {literal}@mul"

    def _describe_item(self, row: JsonObject) -> str | None:
        """Name the item an award belongs to, with its description."""
        label = self._read_value(row, "itemLabel")
        description = self._read_value(row, "itemDescription")
        return f"{label} ({description})" if label and description else label

    @staticmethod
    def _read_value(row: JsonObject, name: str) -> str | None:
        """Read one variable from a SPARQL result row."""
        return (row.get(name) or {}).get("value")

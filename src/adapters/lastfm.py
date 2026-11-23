"""Last.fm: listener charts. These are not official sales charts."""

from src.core.errors import ProviderError, guard_parsing
from src.core.http import HttpClient, ParamValue
from src.core.schema import ChartEntry, parse_int


class LastfmAdapter:
    """Reads Last.fm charts."""

    def __init__(self, http: HttpClient) -> None:
        """Set up the adapter.

        Args:
            http: The client for the API.
        """
        self.source = http.source
        self._http = http

    def get_chart(
        self, scope: str, target: str | None, kind: str, limit: int
    ) -> list[ChartEntry]:
        """Read a chart.

        Args:
            scope: One of global, country, artist.
            target: The country or artist name. Needed unless scope is global.
            kind: One of tracks, artists. Artist scope only has tracks.
            limit: The maximum number of entries.

        Returns:
            The entries, in chart order.

        Raises:
            ProviderError: The arguments don't name a chart, or the call failed.
        """
        source = self._http.source
        if scope != "global" and not target:
            raise ProviderError(source, f"{scope} chart needs a target")
        method, root, row, target_param = self._pick_method(scope, kind)
        params: dict[str, ParamValue] = {
            "method": method,
            "limit": limit,
            "format": "json",
        }
        if target_param:
            params[target_param] = target
        fetched = self._http.get_json("", params)
        label = target if scope != "global" else "global"
        chart = f"Last.fm top {kind}, {label}"
        with guard_parsing(source):
            rows = fetched.data[root][row][:limit]
            return [
                ChartEntry(
                    source=source,
                    url=entry["url"],
                    fetched_at=fetched.fetched_at,
                    chart=chart,
                    rank=rank,
                    name=entry["name"],
                    artist=(entry.get("artist") or {}).get("name"),
                    listeners=parse_int(entry.get("listeners")),
                    playcount=parse_int(entry.get("playcount")),
                    as_of=fetched.fetched_at.date(),
                )
                for rank, entry in enumerate(rows, start=1)
            ]

    def _pick_method(self, scope: str, kind: str) -> tuple[str, str, str, str | None]:
        """Return the API method, response keys and target parameter of a chart."""
        match (scope, kind):
            case ("global", "tracks"):
                return "chart.gettoptracks", "tracks", "track", None
            case ("global", "artists"):
                return "chart.gettopartists", "artists", "artist", None
            case ("country", "tracks"):
                return "geo.gettoptracks", "tracks", "track", "country"
            case ("country", "artists"):
                return "geo.gettopartists", "topartists", "artist", "country"
            case ("artist", "tracks"):
                return "artist.gettoptracks", "toptracks", "track", "artist"
        raise ProviderError(self._http.source, f"no {kind} chart for scope {scope}")

"""Read the user's Spotify playlists."""

import datetime as dt
from collections.abc import Mapping

from src.adapters.spotify import SpotifyClient
from src.core.errors import ProviderError, guard_parsing
from src.core.schema import JsonObject, PlayerItem, Playlist, ToolResult
from src.services.playback import read_player_item


class PlaylistMatchError(Exception):
    """No playlist, or more than one, matches a name. The message is safe to show."""


class PlaylistService:
    """Reads the playlists in the user's Spotify library."""

    def __init__(self, spotify: SpotifyClient, page_size: int, songs_max: int) -> None:
        """Set up the service.

        Args:
            spotify: The client that calls Spotify as the user.
            page_size: Rows asked for per Spotify call.
            songs_max: The most songs show reads from one playlist.
        """
        self._spotify = spotify
        self._page_size = page_size
        self._songs_max = songs_max

    def run_action(
        self, action: str, playlist: str | None = None
    ) -> ToolResult[Playlist]:
        """Run one playlist action.

        Args:
            action: list or show.
            playlist: The playlist name for show, such as "Gym".

        Returns:
            The user's playlists for list, or one playlist with its songs for
            show. Any failure is in `error`.
        """
        problem = self._check_action(action, playlist)
        if problem:
            return ToolResult(error=problem)
        try:
            if action == "list":
                return self._list_playlists()
            return self._show_playlist(playlist or "")
        except (ProviderError, PlaylistMatchError) as exc:
            return ToolResult(error=str(exc))

    @staticmethod
    def _check_action(action: str, playlist: str | None) -> str | None:
        """Return why an action can't run, or None if it can."""
        if action not in ("list", "show"):
            return f"Unknown action {action!r}. Use list or show."
        if action == "show" and not (playlist and playlist.strip()):
            return "show needs a playlist name."
        if playlist and action == "list":
            return "playlist is only for show, not list."
        return None

    def _list_playlists(self) -> ToolResult[Playlist]:
        """Return every playlist the user owns or follows.

        Raises:
            ProviderError: The playlists can't be read.
        """
        source = self._spotify.source
        with guard_parsing(source):
            playlists = [self._build_playlist(row) for row in self._read_playlists()]
        return ToolResult(items=playlists, sources_used=[source])

    def _show_playlist(self, name: str) -> ToolResult[Playlist]:
        """Return one playlist with its songs.

        Args:
            name: The playlist name.

        Raises:
            PlaylistMatchError: No playlist, or more than one, matches.
            ProviderError: The playlist can't be read.
        """
        source = self._spotify.source
        playlist = self._find_playlist(name)
        with guard_parsing(source):
            playlist_name = playlist["name"]
            if not self._can_read_songs(playlist):
                followed = (
                    f"The user only follows {playlist_name!r}. Spotify no longer "
                    "shares the songs of playlists the user doesn't own or "
                    "collaborate on."
                )
                return ToolResult(
                    items=[self._build_playlist(playlist)],
                    sources_used=[source],
                    warnings=[followed],
                )
            path = f"/playlists/{playlist['id']}/items"

        rows, cut = self._read_pages(
            path, self._songs_max, {"additional_types": "track,episode"}
        )
        with guard_parsing(source):
            items = [row["item"] for row in rows if row["item"]]
            songs = [read_player_item(item["type"], item) for item in items]
            result = self._build_playlist(playlist, songs)

        warnings = []
        missing = len(rows) - len(songs)
        if missing:
            warnings.append(
                f"{missing} songs in {playlist_name!r} are no longer on Spotify "
                "and are left out."
            )
        if cut:
            warnings.append(f"Only the first {self._songs_max} songs are shown.")
        return ToolResult(items=[result], sources_used=[source], warnings=warnings)

    def _find_playlist(self, name: str) -> JsonObject:
        """Find one of the user's playlists by name.

        An exact name wins, ignoring case. If none is exact, a name that
        contains the text matches.

        Args:
            name: The playlist name, or part of it.

        Returns:
            Spotify's playlist object.

        Raises:
            PlaylistMatchError: No playlist, or more than one, matches. The
                message lists the names.
            ProviderError: The playlists can't be read.
        """
        playlists = self._read_playlists()
        with guard_parsing(self._spotify.source):
            names = [str(playlist["name"]) for playlist in playlists]
        wanted = name.strip().casefold()
        exact = [i for i, n in enumerate(names) if n.casefold() == wanted]
        matches = exact or [i for i, n in enumerate(names) if wanted in n.casefold()]
        if len(matches) == 1:
            return playlists[matches[0]]
        if matches:
            found = ", ".join(repr(names[i]) for i in matches)
            raise PlaylistMatchError(
                f"{len(matches)} playlists match {name!r}: {found}. Ask the user "
                "which one."
            )
        known = ", ".join(repr(n) for n in names) or "none"
        raise PlaylistMatchError(
            f"No playlist matches {name!r}. The user's playlists: {known}."
        )

    def _read_playlists(self) -> list[JsonObject]:
        """Return every playlist the user owns or follows, as Spotify sends it.

        Raises:
            ProviderError: The playlists can't be read.
        """
        playlists, _ = self._read_pages("/me/playlists")
        return playlists

    def _can_read_songs(self, playlist: JsonObject) -> bool:
        """Say if Spotify shares a playlist's songs with the user.

        It does only when the user owns the playlist or can edit it.

        Raises:
            ProviderError: The user's profile can't be read.
        """
        if playlist["collaborative"]:
            return True
        user = self._spotify.send_request("GET", "/me") or {}
        return playlist["owner"]["id"] == user["id"]

    def _read_pages(
        self,
        path: str,
        row_limit: int | None = None,
        params: Mapping[str, str] | None = None,
    ) -> tuple[list[JsonObject], bool]:
        """Read a list from Spotify, one page at a time.

        Args:
            path: The path of the list, such as "/me/playlists".
            row_limit: The most rows to read. None reads them all.
            params: Other query values.

        Returns:
            The rows, and whether rows were left unread.

        Raises:
            ProviderError: A page can't be read.
        """
        base: dict[str, str | int] = {**(params or {}), "limit": self._page_size}
        rows: list[JsonObject] = []
        while True:
            query = {**base, "offset": len(rows)}
            reply = self._spotify.send_request("GET", path, query) or {}
            with guard_parsing(self._spotify.source):
                page = reply["items"]
                has_next = reply["next"] is not None
            rows.extend(page)
            if row_limit is not None and len(rows) >= row_limit:
                return rows[:row_limit], has_next or len(rows) > row_limit
            if not (page and has_next):
                return rows, False

    def _build_playlist(
        self, playlist: JsonObject, songs: list[PlayerItem] | None = None
    ) -> Playlist:
        """Turn Spotify's playlist object into a Playlist.

        Args:
            playlist: Spotify's playlist object.
            songs: The songs, when they were read.

        Returns:
            The playlist.
        """
        owner = playlist["owner"]
        return Playlist(
            source=self._spotify.source,
            url=playlist["external_urls"]["spotify"],
            fetched_at=dt.datetime.now(dt.UTC),
            name=playlist["name"],
            owner=owner.get("display_name") or owner["id"],
            song_count=(playlist.get("items") or {}).get("total"),
            songs=songs or [],
        )

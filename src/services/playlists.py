"""Read and change the user's Spotify playlists."""

import datetime as dt
import re
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field

from src.adapters.spotify import SpotifyClient
from src.core.errors import ProviderError, guard_parsing
from src.core.schema import (
    JsonObject,
    PlayerItem,
    Playlist,
    PlaylistAction,
    ToolResult,
)
from src.services.playback import read_player_item


class PlaylistMatchError(Exception):
    """No playlist, or more than one, matches a name. The message is safe to show."""


class SongRef(BaseModel):
    """A song named by its title and artist, or by its Spotify url."""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str | None = Field(default=None, description='The title, such as "Hello".')
    artist: str | None = Field(default=None, description='One artist, such as "Adele".')
    url: str | None = Field(
        default=None, description="The song's Spotify url from an earlier result."
    )


class PlaylistService:
    """Reads and changes the playlists in the user's Spotify library."""

    def __init__(
        self,
        spotify: SpotifyClient,
        page_size: int,
        songs_max: int,
        items_per_call: int,
        public: bool,
    ) -> None:
        """Set up the service.

        Args:
            spotify: The client that calls Spotify as the user.
            page_size: Rows asked for per Spotify call.
            songs_max: The most songs show reads from one playlist.
            items_per_call: The most songs added or removed per Spotify call.
            public: Whether new playlists are public.
        """
        self._spotify = spotify
        self._page_size = page_size
        self._songs_max = songs_max
        self._items_per_call = items_per_call
        self._public = public

    def run_action(
        self,
        action: str,
        playlist: str | None = None,
        songs: list[SongRef] | None = None,
        description: str | None = None,
    ) -> ToolResult[Playlist]:
        """Run one playlist action.

        Args:
            action: list, show, create, add or remove.
            playlist: The playlist name, such as "Gym". For every action but
                list.
            songs: The songs to add or remove. For create, add and remove.
            description: The new playlist's description. Only for create.

        Returns:
            For list, the user's playlists. For show, one playlist with its
            songs. For create, add and remove, the playlist with the songs
            that were added or removed. Any failure is in `error`.
        """
        song_list = songs or []
        problem = self._check_action(action, playlist, song_list, description)
        if problem:
            return ToolResult(error=problem)
        name = (playlist or "").strip()
        try:
            if action == "list":
                return self._list_playlists()
            if action == "show":
                return self._show_playlist(name)
            if action == "create":
                return self._create_playlist(name, song_list, description)
            if action == "add":
                return self._add_songs(name, song_list)
            return self._remove_songs(name, song_list)
        except (ProviderError, PlaylistMatchError) as exc:
            return ToolResult(error=str(exc))

    @staticmethod
    def _check_action(
        action: str,
        playlist: str | None,
        songs: list[SongRef],
        description: str | None,
    ) -> str | None:
        """Return why an action can't run, or None if it can."""
        if action not in ("list", "show", "create", "add", "remove"):
            return f"Unknown action {action!r}. Use list, show, create, add or remove."
        if action == "list" and playlist:
            return "playlist is not for list."
        if action != "list" and not (playlist and playlist.strip()):
            return f"{action} needs a playlist name."
        if action in ("list", "show") and songs:
            return f"songs are not for {action}."
        if action in ("add", "remove") and not songs:
            return f"{action} needs songs."
        if any(not (song.title or song.url) for song in songs):
            return "Each song needs a title or a url."
        if action != "create" and description:
            return "description is only for create."
        return None

    def _create_playlist(
        self, name: str, songs: list[SongRef], description: str | None
    ) -> ToolResult[Playlist]:
        """Make a playlist, then add any songs to it.

        Songs are searched for first, so a failed search makes no playlist.

        Args:
            name: The new playlist's name.
            songs: The songs to add.
            description: The playlist's description.

        Raises:
            ProviderError: A search fails, or the playlist can't be made.
        """
        tracks, warnings = self._find_tracks(songs)
        body: JsonObject = {"name": name, "public": self._public}
        if description:
            body["description"] = description
        created = self._spotify.send_request("POST", "/me/playlists", body=body) or {}
        return self._add_tracks(created, "created", tracks, warnings)

    def _add_songs(self, name: str, songs: list[SongRef]) -> ToolResult[Playlist]:
        """Add songs to a playlist the user owns.

        Args:
            name: The playlist name.
            songs: The songs to add.

        Raises:
            PlaylistMatchError: No owned playlist, or more than one, matches.
            ProviderError: The playlists can't be read, or a search fails.
        """
        playlist = self._find_playlist(name, owned_only=True)
        tracks, warnings = self._find_tracks(songs)
        return self._add_tracks(playlist, "added", tracks, warnings)

    def _find_tracks(self, songs: list[SongRef]) -> tuple[list[JsonObject], list[str]]:
        """Look up each song on Spotify.

        A url is read by its id. Otherwise the title and artist are searched.

        Args:
            songs: The songs.

        Returns:
            The tracks found, and a warning for each song not found.

        Raises:
            ProviderError: A lookup fails, as for an unknown id.
        """
        tracks: list[JsonObject] = []
        warnings: list[str] = []
        for song in songs:
            if song.url:
                track_id = _read_track_id(song.url)
                track = self._spotify.read_track(track_id) if track_id else None
            else:
                track = self._spotify.find_track(song.title or "", song.artist)
            if track is None:
                warnings.append(
                    f"No song on Spotify matches {_describe_song(song)!r}. It was "
                    "not added."
                )
            else:
                tracks.append(track)
        return tracks, warnings

    def _add_tracks(
        self,
        playlist: JsonObject,
        action: PlaylistAction,
        tracks: list[JsonObject],
        warnings: list[str],
    ) -> ToolResult[Playlist]:
        """Add tracks to a playlist.

        Args:
            playlist: Spotify's playlist object.
            action: What the result says was done: created or added.
            tracks: Spotify's track objects.
            warnings: Warnings so far, such as songs not found.

        Returns:
            The playlist with the songs that were added. A failed call is in
            `error`.

        Raises:
            ProviderError: Spotify's reply has an unexpected shape.
        """
        source = self._spotify.source
        with guard_parsing(source):
            path = f"/playlists/{playlist['id']}/items"
            uris = [str(track["uri"]) for track in tracks]
        added, error = self._send_uris("POST", path, uris)
        with guard_parsing(source):
            songs = [read_player_item("track", track) for track in tracks[:added]]
            result = self._build_playlist(playlist, action, songs, added)
        return ToolResult(
            items=[result], sources_used=[source], warnings=warnings, error=error
        )

    def _remove_songs(self, name: str, songs: list[SongRef]) -> ToolResult[Playlist]:
        """Remove songs from a playlist the user owns.

        Songs are matched only against the playlist's own songs, never by
        search. Spotify removes every copy of a matched song.

        Args:
            name: The playlist name.
            songs: The songs to remove.

        Returns:
            The playlist with the songs that were removed. Songs with no
            match, or more than one, are in `warnings`. A failed call is in
            `error`.

        Raises:
            PlaylistMatchError: No owned playlist, or more than one, matches.
            ProviderError: The playlist can't be read.
        """
        source = self._spotify.source
        playlist = self._find_playlist(name, owned_only=True)
        with guard_parsing(source):
            path = f"/playlists/{playlist['id']}/items"
        rows, _ = self._read_pages(path, params={"additional_types": "track,episode"})
        with guard_parsing(source):
            tracks = [
                row["item"]
                for row in rows
                if row["item"] and row["item"]["type"] == "track"
            ]
            picked, warnings = self._pick_tracks(songs, tracks, playlist["name"])
        uris = list(picked)
        removed, error = self._send_uris("DELETE", path, uris)
        with guard_parsing(source):
            gone = set(uris[:removed])
            rows_removed = sum(1 for track in tracks if track["uri"] in gone)
            removed_songs = [
                read_player_item("track", picked[uri]) for uri in uris[:removed]
            ]
            result = self._build_playlist(
                playlist, "removed", removed_songs, -rows_removed
            )
        return ToolResult(
            items=[result], sources_used=[source], warnings=warnings, error=error
        )

    def _pick_tracks(
        self, songs: list[SongRef], tracks: list[JsonObject], playlist_name: str
    ) -> tuple[dict[str, JsonObject], list[str]]:
        """Pick the playlist track each song names.

        Args:
            songs: The songs to remove.
            tracks: The playlist's tracks.
            playlist_name: The playlist name, for the warnings.

        Returns:
            The picked tracks by URI, and a warning for each song with no
            match or more than one.
        """
        picked: dict[str, JsonObject] = {}
        warnings: list[str] = []
        for song in songs:
            matches = self._match_tracks(song, tracks)
            label = _describe_song(song)
            if len(matches) == 1:
                picked[matches[0]["uri"]] = matches[0]
            elif matches:
                items = [read_player_item("track", track) for track in matches]
                found = "; ".join(f"{item.name} by {item.artist}" for item in items)
                warnings.append(
                    f"{len(matches)} songs in {playlist_name!r} match {label!r}: "
                    f"{found}. None was removed. Ask the user which one."
                )
            else:
                warnings.append(
                    f"No song in {playlist_name!r} matches {label!r}. It was not "
                    "removed."
                )
        return picked, warnings

    @staticmethod
    def _match_tracks(song: SongRef, tracks: list[JsonObject]) -> list[JsonObject]:
        """Return the tracks a song names, one per URI.

        A url matches its own track. Otherwise the title must match, and the
        artist too when given. Case is ignored.

        Args:
            song: The song.
            tracks: Spotify's track objects.

        Returns:
            The matching tracks.
        """
        track_id = _read_track_id(song.url or "")
        uri = f"spotify:track:{track_id}" if track_id else None
        title = (song.title or "").casefold()
        artist = (song.artist or "").casefold()
        matches: dict[str, JsonObject] = {}
        for track in tracks:
            if song.url:
                named = track["uri"] == uri
            else:
                artists = [str(a["name"]).casefold() for a in track["artists"]]
                same_title = str(track["name"]).casefold() == title
                named = same_title and (not artist or artist in artists)
            if named:
                matches[track["uri"]] = track
        return list(matches.values())

    def _send_uris(
        self, method: str, path: str, uris: list[str]
    ) -> tuple[int, str | None]:
        """Add or remove songs, at most items_per_call per Spotify call.

        Args:
            method: POST adds the songs. DELETE removes them.
            path: The playlist's items path.
            uris: The songs' Spotify URIs.

        Returns:
            How many URIs were sent, and the error that stopped the rest, if
            any.
        """
        size = self._items_per_call
        for start in range(0, len(uris), size):
            group = uris[start : start + size]
            if method == "POST":
                body: JsonObject = {"uris": group}
            else:
                body = {"items": [{"uri": uri} for uri in group]}
            try:
                self._spotify.send_request(method, path, body=body)
            except ProviderError as exc:
                return start, str(exc)
        return len(uris), None

    def _list_playlists(self) -> ToolResult[Playlist]:
        """Return every playlist the user owns or follows.

        Raises:
            ProviderError: The playlists can't be read.
        """
        source = self._spotify.source
        with guard_parsing(source):
            playlists = [
                self._build_playlist(row, "listed") for row in self._read_playlists()
            ]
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
                    items=[self._build_playlist(playlist, "shown")],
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
            result = self._build_playlist(playlist, "shown", songs)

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

    def _find_playlist(self, name: str, owned_only: bool = False) -> JsonObject:
        """Find one of the user's playlists by name.

        An exact name wins, ignoring case. If none is exact, a name that
        contains the text matches.

        Args:
            name: The playlist name, or part of it.
            owned_only: Match only the playlists the user owns.

        Returns:
            Spotify's playlist object.

        Raises:
            PlaylistMatchError: No playlist, or more than one, matches. The
                message lists the names.
            ProviderError: The playlists can't be read.
        """
        playlists = self._read_playlists()
        if owned_only:
            user_id = self._read_user_id()
            with guard_parsing(self._spotify.source):
                playlists = [p for p in playlists if p["owner"]["id"] == user_id]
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
        which = "own playlists" if owned_only else "playlists"
        raise PlaylistMatchError(
            f"No playlist matches {name!r}. The user's {which}: {known}."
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
        return playlist["owner"]["id"] == self._read_user_id()

    def _read_user_id(self) -> str:
        """Return the user's Spotify id.

        Raises:
            ProviderError: The user's profile can't be read.
        """
        user = self._spotify.send_request("GET", "/me") or {}
        with guard_parsing(self._spotify.source):
            return str(user["id"])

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
        self,
        playlist: JsonObject,
        action: PlaylistAction,
        songs: list[PlayerItem] | None = None,
        count_change: int = 0,
    ) -> Playlist:
        """Turn Spotify's playlist object into a Playlist.

        Args:
            playlist: Spotify's playlist object.
            action: What the tool did.
            songs: The songs that were shown, added or removed.
            count_change: Songs added, or minus songs removed, since Spotify
                sent the playlist.

        Returns:
            The playlist.
        """
        owner = playlist["owner"]
        total = (playlist.get("items") or {}).get("total")
        return Playlist(
            source=self._spotify.source,
            url=playlist["external_urls"]["spotify"],
            fetched_at=dt.datetime.now(dt.UTC),
            action=action,
            name=playlist["name"],
            owner=owner.get("display_name") or owner["id"],
            song_count=None if total is None else total + count_change,
            songs=songs or [],
        )


def _read_track_id(url: str) -> str | None:
    """Return the track id in a Spotify url or URI.

    Args:
        url: A url such as "https://open.spotify.com/track/<id>", or a URI
            such as "spotify:track:<id>".

    Returns:
        The id, or None if the text has none.
    """
    found = re.search(r"(?:spotify:track:|/track/)([A-Za-z0-9]{22})\b", url)
    return found.group(1) if found else None


def _describe_song(song: SongRef) -> str:
    """Return a short label for a song, for warnings."""
    if song.url:
        return song.url
    if song.artist:
        return f"{song.title} by {song.artist}"
    return song.title or ""

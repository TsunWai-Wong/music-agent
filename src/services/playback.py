"""Read and control the user's Spotify player."""

import datetime as dt

from src.adapters.spotify import SpotifyClient
from src.core.errors import ProviderError, guard_parsing
from src.core.schema import JsonObject, Playback, PlayerItem, ToolResult


class PlaybackService:
    """Reads and controls playback on the user's active Spotify device."""

    def __init__(self, spotify: SpotifyClient, queue_limit: int) -> None:
        """Set up the service.

        Args:
            spotify: The client that calls Spotify as the user.
            queue_limit: How many queued songs status shows.
        """
        self._spotify = spotify
        self._queue_limit = queue_limit

    def run_action(self, action: str, song: str | None = None) -> ToolResult[Playback]:
        """Run one playback action.

        Args:
            action: status, play, pause, next, previous or queue.
            song: The song to play or queue, such as "Hello Adele". Play
                with no song resumes.

        Returns:
            What is playing for status, or what the action did. Any failure
            is in `error`.
        """
        problem = self._check_action(action, song)
        if problem:
            return ToolResult(error=problem)
        try:
            if action == "status":
                return self._read_status()
            return self._change_playback(action, song)
        except ProviderError as exc:
            return ToolResult(error=str(exc))

    @staticmethod
    def _check_action(action: str, song: str | None) -> str | None:
        """Return why an action can't run, or None if it can."""
        if action not in ("status", "play", "pause", "next", "previous", "queue"):
            return (
                f"Unknown action {action!r}. Use status, play, pause, next, "
                "previous or queue."
            )
        if action == "queue" and not song:
            return "queue needs a song."
        if song and action not in ("play", "queue"):
            return f"song is only for play and queue, not {action}."
        return None

    def _read_status(self) -> ToolResult[Playback]:
        """Read what is playing and the next songs in the queue.

        Raises:
            ProviderError: The player can't be read.
        """
        source = self._spotify.source
        state = self._spotify.send_request(
            "GET", "/me/player", {"additional_types": "track,episode"}
        )
        if state is None:
            return ToolResult(sources_used=[source], warnings=["Nothing is playing."])
        with guard_parsing(source):
            current = self._read_item(
                state["currently_playing_type"], state.get("item")
            )
            device = state["device"]["name"]
            is_playing = state["is_playing"]

        warnings = []
        try:
            queue = self._read_queue()
        except ProviderError as exc:
            queue = []
            warnings.append(f"The queue can't be read: {exc}")
        playback = Playback(
            source=source,
            fetched_at=dt.datetime.now(dt.UTC),
            action="status",
            device=device,
            is_playing=is_playing,
            queue=queue,
            **current.model_dump(),
        )
        return ToolResult(items=[playback], sources_used=[source], warnings=warnings)

    def _read_queue(self) -> list[PlayerItem]:
        """Return the next songs in the queue.

        Raises:
            ProviderError: The queue can't be read, as on Spotify Free.
        """
        reply = self._spotify.send_request("GET", "/me/player/queue")
        with guard_parsing(self._spotify.source):
            items = (reply or {})["queue"][: self._queue_limit]
            return [self._read_item(item["type"], item) for item in items]

    def _change_playback(self, action: str, song: str | None) -> ToolResult[Playback]:
        """Run play, pause, next, previous or queue, and say what was done.

        Args:
            action: The checked action.
            song: The song to play or queue.

        Returns:
            What was done, with the song it picked if there is one.

        Raises:
            ProviderError: The call failed, such as with no active device.
        """
        source = self._spotify.source
        track = self._spotify.find_track(song) if song else None
        if song and track is None:
            return ToolResult(error=f"No song on Spotify matches {song!r}.")
        with guard_parsing(source):
            uri = track["uri"] if track else None
            picked = self._read_item("track", track) if track else None

        if action == "play":
            body = {"uris": [uri]} if uri else None
            self._spotify.send_request("PUT", "/me/player/play", body=body)
        elif action == "queue":
            self._spotify.send_request("POST", "/me/player/queue", {"uri": uri})
        elif action == "pause":
            self._spotify.send_request("PUT", "/me/player/pause")
        elif action == "next":
            self._spotify.send_request("POST", "/me/player/next")
        else:
            self._spotify.send_request("POST", "/me/player/previous")

        playback = Playback(
            source=source,
            fetched_at=dt.datetime.now(dt.UTC),
            action=action,
            **(picked.model_dump() if picked else {}),
        )
        return ToolResult(items=[playback], sources_used=[source])

    @staticmethod
    def _read_item(spotify_type: str, item: JsonObject | None) -> PlayerItem:
        """Read a track or episode. An ad or unknown item has no details.

        Args:
            spotify_type: Spotify's type: track, episode, ad or unknown.
            item: Spotify's track or episode object.

        Returns:
            The item. Its kind is song, episode, ad or unknown.
        """
        if not item or spotify_type not in ("track", "episode"):
            return PlayerItem(kind="ad" if spotify_type == "ad" else "unknown")
        if spotify_type == "track":
            artist = ", ".join(person["name"] for person in item["artists"])
        else:
            artist = item["show"]["name"]
        return PlayerItem(
            kind="song" if spotify_type == "track" else "episode",
            name=item["name"],
            artist=artist,
            url=item["external_urls"].get("spotify"),
        )

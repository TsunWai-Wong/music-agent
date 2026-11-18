"""Tests for PlaybackService, with a fake Spotify client."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

import pytest

from src.adapters.spotify import SpotifyClient
from src.core.errors import ProviderError
from src.core.schema import JsonObject
from src.services.playback import PlaybackService

_NO_DEVICE = ProviderError("spotify", "no active device. Ask the user to open Spotify.")


class _FakeSpotify:
    """Answers each path from a dict. A ProviderError in it is raised."""

    source = "spotify"

    def __init__(
        self,
        replies: dict[str, JsonObject | ProviderError | None],
        track: JsonObject | None = None,
    ) -> None:
        """Set up the fake.

        Args:
            replies: The reply for each path. A missing path replies None.
            track: What find_track returns.
        """
        self.replies = replies
        self.track = track
        self.calls: list[
            tuple[str, str, Mapping[str, str | int] | None, JsonObject | None]
        ] = []

    def send_request(
        self,
        method: str,
        path: str,
        params: Mapping[str, str | int] | None = None,
        body: JsonObject | None = None,
    ) -> JsonObject | None:
        """Record the call and return its reply."""
        self.calls.append((method, path, params, body))
        reply = self.replies.get(path)
        if isinstance(reply, ProviderError):
            raise reply
        return reply

    def find_track(self, query: str) -> JsonObject | None:
        """Return the track set up for the test."""
        return self.track


def _make_service(fake: _FakeSpotify) -> PlaybackService:
    """Return a service that shows at most two queued songs."""
    return PlaybackService(cast(SpotifyClient, fake), queue_limit=2)


def _make_track(name: str, artist: str, local: bool = False) -> JsonObject:
    """Return a track shaped like Spotify's. A local file has no link."""
    return {
        "type": "track",
        "uri": f"spotify:track:{name}",
        "name": name,
        "artists": [{"name": artist}],
        "external_urls": {} if local else {"spotify": f"https://open.test/{name}"},
    }


def _make_player(
    spotify_type: str, item: JsonObject | None, is_playing: bool = True
) -> JsonObject:
    """Return a player state shaped like Spotify's."""
    return {
        "device": {"name": "Laptop"},
        "is_playing": is_playing,
        "currently_playing_type": spotify_type,
        "item": item,
    }


def _make_queue(*names: str) -> JsonObject:
    """Return a queue reply with one track per name."""
    return {"queue": [_make_track(name, "Artist") for name in names]}


def test_status_song() -> None:
    """Status gives the song, device, state and the first queued songs."""
    fake = _FakeSpotify(
        {
            "/me/player": _make_player("track", _make_track("Hello", "Adele")),
            "/me/player/queue": _make_queue("Halo", "Skyfall", "Rolling"),
        }
    )
    result = _make_service(fake).run_action("status")

    assert result.error is None
    assert result.warnings == []
    playback = result.items[0]
    assert (playback.kind, playback.name, playback.artist) == ("song", "Hello", "Adele")
    assert playback.url == "https://open.test/Hello"
    assert playback.device == "Laptop"
    assert playback.is_playing is True
    assert [item.name for item in playback.queue] == ["Halo", "Skyfall"]
    assert fake.calls[0][2] == {"additional_types": "track,episode"}


def test_status_episode() -> None:
    """An episode gives its show as the artist."""
    episode = {
        "type": "episode",
        "name": "Episode 1",
        "show": {"name": "Music Talk"},
        "external_urls": {"spotify": "https://open.test/episode"},
    }
    fake = _FakeSpotify({"/me/player": _make_player("episode", episode)})
    playback = _make_service(fake).run_action("status").items[0]
    assert (playback.kind, playback.name, playback.artist) == (
        "episode",
        "Episode 1",
        "Music Talk",
    )


def test_status_ad() -> None:
    """An ad has a kind but no details."""
    fake = _FakeSpotify({"/me/player": _make_player("ad", None)})
    result = _make_service(fake).run_action("status")
    playback = result.items[0]
    assert result.error is None
    assert (playback.kind, playback.name, playback.url) == ("ad", None, None)


def test_status_paused() -> None:
    """A paused song says it is not playing."""
    fake = _FakeSpotify(
        {"/me/player": _make_player("track", _make_track("Hello", "Adele"), False)}
    )
    playback = _make_service(fake).run_action("status").items[0]
    assert playback.is_playing is False


def test_status_local_song() -> None:
    """A song from a local file has no link."""
    fake = _FakeSpotify(
        {"/me/player": _make_player("track", _make_track("Demo", "Me", local=True))}
    )
    result = _make_service(fake).run_action("status")
    assert result.error is None
    assert result.items[0].url is None


def test_status_nothing_playing() -> None:
    """Nothing playing is a warning, not an error. The queue isn't read."""
    fake = _FakeSpotify({"/me/player": None})
    result = _make_service(fake).run_action("status")
    assert result.error is None
    assert result.items == []
    assert result.warnings == ["Nothing is playing."]
    assert len(fake.calls) == 1


def test_status_queue_unreadable() -> None:
    """A queue that can't be read still returns the song, with a warning."""
    fake = _FakeSpotify(
        {
            "/me/player": _make_player("track", _make_track("Hello", "Adele")),
            "/me/player/queue": ProviderError("spotify", "this needs Spotify Premium."),
        }
    )
    result = _make_service(fake).run_action("status")
    assert result.error is None
    assert result.items[0].name == "Hello"
    assert result.items[0].queue == []
    assert "queue" in result.warnings[0]
    assert "Premium" in result.warnings[0]


def test_status_player_fails() -> None:
    """A player that can't be read is an error."""
    fake = _FakeSpotify({"/me/player": ProviderError("spotify", "timed out")})
    result = _make_service(fake).run_action("status")
    assert result.error == "spotify failed: timed out"


def test_play_song() -> None:
    """Play with a song starts that song and says which one it picked."""
    fake = _FakeSpotify({}, track=_make_track("Hello", "Adele"))
    result = _make_service(fake).run_action("play", "Hello Adele")
    assert result.error is None
    assert (result.items[0].action, result.items[0].name) == ("play", "Hello")
    assert fake.calls == [
        ("PUT", "/me/player/play", None, {"uris": ["spotify:track:Hello"]})
    ]


def test_play_resumes() -> None:
    """Play with no song resumes."""
    fake = _FakeSpotify({})
    result = _make_service(fake).run_action("play")
    assert result.error is None
    assert result.items[0].name is None
    assert fake.calls == [("PUT", "/me/player/play", None, None)]


def test_queue_song() -> None:
    """Queue adds the picked song to the queue."""
    fake = _FakeSpotify({}, track=_make_track("Halo", "Beyonce"))
    result = _make_service(fake).run_action("queue", "Halo")
    assert result.error is None
    assert result.items[0].name == "Halo"
    assert fake.calls == [
        ("POST", "/me/player/queue", {"uri": "spotify:track:Halo"}, None)
    ]


@pytest.mark.parametrize(
    ("action", "method", "path"),
    [
        ("pause", "PUT", "/me/player/pause"),
        ("next", "POST", "/me/player/next"),
        ("previous", "POST", "/me/player/previous"),
    ],
)
def test_control_action(action: str, method: str, path: str) -> None:
    """Pause, next and previous send one call and say what they did."""
    fake = _FakeSpotify({})
    result = _make_service(fake).run_action(action)
    assert result.error is None
    assert result.items[0].action == action
    assert fake.calls == [(method, path, None, None)]


@pytest.mark.parametrize("action", ["play", "pause", "next", "previous"])
def test_no_active_device(action: str) -> None:
    """A failed action comes back in error."""
    fake = _FakeSpotify({f"/me/player/{action}": _NO_DEVICE})
    result = _make_service(fake).run_action(action)
    assert result.items == []
    assert result.error is not None
    assert "no active device" in result.error


def test_queue_without_song() -> None:
    """Queue needs a song. Nothing is sent."""
    fake = _FakeSpotify({})
    result = _make_service(fake).run_action("queue")
    assert result.error == "queue needs a song."
    assert fake.calls == []


def test_song_not_found() -> None:
    """A song with no match is an error. Nothing is played."""
    fake = _FakeSpotify({}, track=None)
    result = _make_service(fake).run_action("play", "zzzz")
    assert result.error is not None
    assert "zzzz" in result.error
    assert fake.calls == []


def test_song_with_pause() -> None:
    """A song is only for play and queue."""
    fake = _FakeSpotify({})
    result = _make_service(fake).run_action("pause", "Hello")
    assert result.error is not None
    assert fake.calls == []


def test_unknown_action() -> None:
    """An unknown action is an error."""
    result = _make_service(_FakeSpotify({})).run_action("shuffle")
    assert result.error is not None
    assert "shuffle" in result.error

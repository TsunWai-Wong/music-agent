"""Tests for PlaylistService, with a fake Spotify client."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from src.adapters.spotify import SpotifyClient
from src.core.errors import ProviderError
from src.core.schema import JsonObject
from src.services.playlists import PlaylistService

_USER_ID = "me"
_Reply = JsonObject | ProviderError | None


class _FakeSpotify:
    """Answers each path from a dict. A list gives one reply per call."""

    source = "spotify"

    def __init__(self, replies: dict[str, _Reply | list[_Reply]]) -> None:
        """Set up the fake.

        Args:
            replies: The reply for each path. A missing path replies None. A
                ProviderError is raised.
        """
        self.replies = replies
        self.calls: list[tuple[str, Mapping[str, str | int] | None]] = []

    def send_request(
        self,
        method: str,
        path: str,
        params: Mapping[str, str | int] | None = None,
        body: JsonObject | None = None,
    ) -> JsonObject | None:
        """Record the call and return its reply."""
        self.calls.append((path, params))
        reply = self.replies.get(path)
        if isinstance(reply, list):
            reply = reply.pop(0)
        if isinstance(reply, ProviderError):
            raise reply
        return reply

    def read_paths(self) -> list[str]:
        """Return the path of each call, in order."""
        return [path for path, _ in self.calls]


def _make_service(fake: _FakeSpotify) -> PlaylistService:
    """Return a service that reads two rows per page and at most three songs."""
    return PlaylistService(cast(SpotifyClient, fake), page_size=2, songs_max=3)


def _make_playlist(
    name: str, owner: str = _USER_ID, collaborative: bool = False
) -> JsonObject:
    """Return a playlist shaped like Spotify's."""
    return {
        "id": name.lower().replace(" ", "-"),
        "name": name,
        "collaborative": collaborative,
        "owner": {"id": owner, "display_name": owner.title()},
        "external_urls": {"spotify": f"https://open.test/{name}"},
        "items": {"total": 3},
    }


def _make_row(name: str | None) -> JsonObject:
    """Return a playlist row. No name gives a row whose item is null."""
    if name is None:
        return {"is_local": False, "item": None}
    track = {
        "type": "track",
        "name": name,
        "artists": [{"name": "Artist"}],
        "external_urls": {"spotify": f"https://open.test/{name}"},
    }
    return {"is_local": False, "item": track}


def _make_page(rows: list[JsonObject], has_next: bool = False) -> JsonObject:
    """Return one page of a Spotify list."""
    return {"items": rows, "next": "https://api.test/next" if has_next else None}


def _make_library(*playlists: JsonObject) -> dict[str, _Reply | list[_Reply]]:
    """Return replies for a user who has these playlists."""
    return {"/me/playlists": _make_page(list(playlists)), "/me": {"id": _USER_ID}}


def test_list_playlists() -> None:
    """List gives each playlist's name, owner, count and link, with no songs."""
    fake = _FakeSpotify(_make_library(_make_playlist("Gym")))
    result = _make_service(fake).run_action("list")

    assert result.error is None
    playlist = result.items[0]
    assert (playlist.name, playlist.owner, playlist.song_count) == ("Gym", "Me", 3)
    assert playlist.url == "https://open.test/Gym"
    assert playlist.songs == []
    assert fake.calls == [("/me/playlists", {"limit": 2, "offset": 0})]


def test_list_reads_every_page() -> None:
    """List follows next until the last page."""
    pages: list[_Reply] = [
        _make_page([_make_playlist("A"), _make_playlist("B")], has_next=True),
        _make_page([_make_playlist("C")]),
    ]
    fake = _FakeSpotify({"/me/playlists": pages})
    result = _make_service(fake).run_action("list")

    assert [playlist.name for playlist in result.items] == ["A", "B", "C"]
    assert [params for _, params in fake.calls] == [
        {"limit": 2, "offset": 0},
        {"limit": 2, "offset": 2},
    ]


def test_show_one_match() -> None:
    """Show finds the playlist, ignoring case, and gives its songs."""
    replies = _make_library(_make_playlist("Gym"), _make_playlist("Chill"))
    replies["/playlists/gym/items"] = _make_page([_make_row("Run"), _make_row("Lift")])
    fake = _FakeSpotify(replies)
    result = _make_service(fake).run_action("show", "gym")

    assert result.error is None
    assert result.warnings == []
    playlist = result.items[0]
    assert playlist.name == "Gym"
    assert [(song.kind, song.name) for song in playlist.songs] == [
        ("song", "Run"),
        ("song", "Lift"),
    ]
    assert fake.calls[-1] == (
        "/playlists/gym/items",
        {"additional_types": "track,episode", "limit": 2, "offset": 0},
    )


def test_show_exact_name_wins() -> None:
    """An exact name wins over a name that only contains the text."""
    replies = _make_library(_make_playlist("Gym"), _make_playlist("Gym Mix"))
    replies["/playlists/gym/items"] = _make_page([])
    result = _make_service(_FakeSpotify(replies)).run_action("show", "Gym")
    assert result.error is None
    assert result.items[0].name == "Gym"


def test_show_part_of_name() -> None:
    """With no exact name, a name that contains the text matches."""
    replies = _make_library(_make_playlist("Gym Mix"), _make_playlist("Chill"))
    replies["/playlists/gym-mix/items"] = _make_page([])
    result = _make_service(_FakeSpotify(replies)).run_action("show", "gym")
    assert result.error is None
    assert result.items[0].name == "Gym Mix"


def test_show_no_match() -> None:
    """No match is an error that lists the user's playlists."""
    fake = _FakeSpotify(_make_library(_make_playlist("Gym"), _make_playlist("Chill")))
    result = _make_service(fake).run_action("show", "Party")

    assert result.items == []
    assert result.error == (
        "No playlist matches 'Party'. The user's playlists: 'Gym', 'Chill'."
    )
    assert fake.read_paths() == ["/me/playlists"]


def test_show_two_matches() -> None:
    """Two matches is an error that lists both. No songs are read."""
    fake = _FakeSpotify(
        _make_library(_make_playlist("Gym Mix"), _make_playlist("Gym Hits"))
    )
    result = _make_service(fake).run_action("show", "gym")

    assert result.items == []
    assert result.error is not None
    assert "'Gym Mix', 'Gym Hits'" in result.error
    assert fake.read_paths() == ["/me/playlists"]


def test_show_null_item() -> None:
    """A row whose item is null is left out, with a warning."""
    replies = _make_library(_make_playlist("Gym"))
    replies["/playlists/gym/items"] = _make_page([_make_row("Run"), _make_row(None)])
    result = _make_service(_FakeSpotify(replies)).run_action("show", "Gym")

    assert result.error is None
    assert [song.name for song in result.items[0].songs] == ["Run"]
    assert result.warnings == [
        "1 songs in 'Gym' are no longer on Spotify and are left out."
    ]


def test_show_followed_playlist() -> None:
    """A playlist the user only follows gives a warning. No songs are read."""
    fake = _FakeSpotify(_make_library(_make_playlist("Hits", owner="spotify")))
    result = _make_service(fake).run_action("show", "Hits")

    assert result.error is None
    assert result.items[0].songs == []
    assert "only follows" in result.warnings[0]
    assert fake.read_paths() == ["/me/playlists", "/me"]


def test_show_collaborative_playlist() -> None:
    """A collaborative playlist's songs are read, even when another user owns it."""
    replies = _make_library(_make_playlist("Trip", owner="friend", collaborative=True))
    replies["/playlists/trip/items"] = _make_page([_make_row("Road")])
    fake = _FakeSpotify(replies)
    result = _make_service(fake).run_action("show", "Trip")

    assert result.error is None
    assert [song.name for song in result.items[0].songs] == ["Road"]
    assert "/me" not in fake.read_paths()


def test_show_stops_at_songs_max() -> None:
    """Show reads at most songs_max songs and says the list was cut."""
    pages: list[_Reply] = [
        _make_page([_make_row("1"), _make_row("2")], has_next=True),
        _make_page([_make_row("3"), _make_row("4")], has_next=True),
    ]
    replies = _make_library(_make_playlist("Gym"))
    replies["/playlists/gym/items"] = pages
    result = _make_service(_FakeSpotify(replies)).run_action("show", "Gym")

    assert [song.name for song in result.items[0].songs] == ["1", "2", "3"]
    assert result.warnings == ["Only the first 3 songs are shown."]


def test_show_songs_fail() -> None:
    """Songs that can't be read are an error."""
    replies = _make_library(_make_playlist("Gym"))
    replies["/playlists/gym/items"] = ProviderError("spotify", "HTTP 403: Forbidden")
    result = _make_service(_FakeSpotify(replies)).run_action("show", "Gym")
    assert result.items == []
    assert result.error == "spotify failed: HTTP 403: Forbidden"


def test_show_needs_name() -> None:
    """Show needs a playlist name. Nothing is sent."""
    fake = _FakeSpotify({})
    result = _make_service(fake).run_action("show", " ")
    assert result.error == "show needs a playlist name."
    assert fake.calls == []


def test_list_with_name() -> None:
    """A playlist name is only for show."""
    fake = _FakeSpotify({})
    result = _make_service(fake).run_action("list", "Gym")
    assert result.error is not None
    assert fake.calls == []


def test_unknown_action() -> None:
    """An unknown action is an error."""
    result = _make_service(_FakeSpotify({})).run_action("delete")
    assert result.error is not None
    assert "delete" in result.error

"""Tests for PlaylistService, with a fake Spotify client."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import cast

import pytest
from pydantic import ValidationError

from src.adapters.spotify import SpotifyClient
from src.core.errors import ProviderError
from src.core.schema import JsonObject
from src.services.playlists import PlaylistService, SongRef
from src.tools.spotify_playlists import build_playlist_tools

_USER_ID = "me"
_Reply = JsonObject | ProviderError | None
_Tracks = dict[tuple[str, str | None], JsonObject]
_NO_TITLE = "Each song needs a title or a url."


class _FakeSpotify:
    """Answers each call from a dict. A list gives one reply per call."""

    source = "spotify"

    def __init__(
        self,
        replies: dict[str, _Reply | list[_Reply]],
        tracks: _Tracks | None = None,
    ) -> None:
        """Set up the fake.

        Args:
            replies: The reply for each call. A GET is keyed by its path, any
                other call by "METHOD path". A missing key replies None. A
                ProviderError is raised.
            tracks: The search result for each title and artist. A missing
                search finds nothing. read_track finds these tracks too.
        """
        self.replies = replies
        self.tracks = tracks or {}
        self.calls: list[tuple[str, Mapping[str, str | int] | None]] = []
        self.changes: list[tuple[str, str, JsonObject | None]] = []
        self.searches: list[tuple[str, str | None]] = []
        self.reads: list[str] = []

    def send_request(
        self,
        method: str,
        path: str,
        params: Mapping[str, str | int] | None = None,
        body: JsonObject | None = None,
    ) -> JsonObject | None:
        """Record the call and return its reply."""
        self.calls.append((path, params))
        key = path
        if method != "GET":
            self.changes.append((method, path, body))
            key = f"{method} {path}"
        reply = self.replies.get(key)
        if isinstance(reply, list):
            reply = reply.pop(0)
        if isinstance(reply, ProviderError):
            raise reply
        return reply

    def find_track(self, title: str, artist: str | None = None) -> JsonObject | None:
        """Record the search and return its track."""
        self.searches.append((title, artist))
        return self.tracks.get((title, artist))

    def read_track(self, track_id: str) -> JsonObject:
        """Record the read and return the track with this id."""
        self.reads.append(track_id)
        for track in self.tracks.values():
            if track["uri"] == f"spotify:track:{track_id}":
                return track
        raise ProviderError("spotify", "HTTP 404: Not found")

    def read_paths(self) -> list[str]:
        """Return the path of each call, in order."""
        return [path for path, _ in self.calls]


def _make_service(fake: _FakeSpotify) -> PlaylistService:
    """Return a service that reads two rows per page, at most three songs, and
    changes two songs per call."""
    return PlaylistService(
        cast(SpotifyClient, fake),
        page_size=2,
        songs_max=3,
        items_per_call=2,
        public=False,
    )


def _make_playlist(
    name: str, owner: str = _USER_ID, collaborative: bool = False, total: int = 3
) -> JsonObject:
    """Return a playlist shaped like Spotify's."""
    return {
        "id": name.lower().replace(" ", "-"),
        "name": name,
        "collaborative": collaborative,
        "owner": {"id": owner, "display_name": owner.title()},
        "external_urls": {"spotify": f"https://open.test/{name}"},
        "items": {"total": total},
    }


def _make_track(
    name: str, artist: str = "Artist", track_id: str | None = None
) -> JsonObject:
    """Return a track shaped like Spotify's. Its id is name-artist by default."""
    return {
        "type": "track",
        "uri": f"spotify:track:{track_id or f'{name}-{artist}'}",
        "name": name,
        "artists": [{"name": artist}],
        "external_urls": {"spotify": f"https://open.test/{name}"},
    }


def _make_row(name: str | None, artist: str = "Artist") -> JsonObject:
    """Return a playlist row. No name gives a row whose item is null."""
    if name is None:
        return {"is_local": False, "item": None}
    return {"is_local": False, "item": _make_track(name, artist)}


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
    assert playlist.action == "listed"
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
    assert (playlist.action, playlist.name) == ("shown", "Gym")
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


def test_create_without_songs() -> None:
    """Create makes a private playlist with its description, and adds nothing."""
    fake = _FakeSpotify({"POST /me/playlists": _make_playlist("Rainy Day", total=0)})
    result = _make_service(fake).run_action(
        "create", " Rainy Day ", description="Mellow"
    )

    assert result.error is None
    playlist = result.items[0]
    assert playlist.action == "created"
    assert (playlist.name, playlist.song_count, playlist.songs) == ("Rainy Day", 0, [])
    assert playlist.url == "https://open.test/Rainy Day"
    body = {"name": "Rainy Day", "public": False, "description": "Mellow"}
    assert fake.changes == [("POST", "/me/playlists", body)]


def test_create_with_songs() -> None:
    """Create searches each song by title and artist, then adds them in one call."""
    tracks: _Tracks = {
        ("Hello", "Adele"): _make_track("Hello", "Adele"),
        ("Halo", "Beyoncé"): _make_track("Halo", "Beyoncé"),
    }
    replies: dict[str, _Reply | list[_Reply]] = {
        "POST /me/playlists": _make_playlist("Rainy Day", total=0)
    }
    fake = _FakeSpotify(replies, tracks)
    songs = [
        SongRef(title="Hello", artist="Adele"),
        SongRef(title="Halo", artist="Beyoncé"),
    ]
    result = _make_service(fake).run_action("create", "Rainy Day", songs)

    assert result.error is None
    playlist = result.items[0]
    assert [(song.name, song.artist) for song in playlist.songs] == [
        ("Hello", "Adele"),
        ("Halo", "Beyoncé"),
    ]
    assert playlist.song_count == 2
    assert fake.searches == [("Hello", "Adele"), ("Halo", "Beyoncé")]
    uris = ["spotify:track:Hello-Adele", "spotify:track:Halo-Beyoncé"]
    assert fake.changes[1] == ("POST", "/playlists/rainy-day/items", {"uris": uris})


def test_add_song_not_found() -> None:
    """A song the search can't find is a warning. The others are added."""
    tracks: _Tracks = {("Hello", "Adele"): _make_track("Hello", "Adele")}
    fake = _FakeSpotify(_make_library(_make_playlist("Gym")), tracks)
    songs = [SongRef(title="Hello", artist="Adele"), SongRef(title="Nope")]
    result = _make_service(fake).run_action("add", "gym", songs)

    assert result.error is None
    assert result.warnings == ["No song on Spotify matches 'Nope'. It was not added."]
    playlist = result.items[0]
    assert playlist.action == "added"
    assert [song.name for song in playlist.songs] == ["Hello"]
    assert playlist.song_count == 4
    body = {"uris": ["spotify:track:Hello-Adele"]}
    assert fake.changes == [("POST", "/playlists/gym/items", body)]


def test_add_by_url_and_uri() -> None:
    """A Spotify url or URI is read by its id, with no search."""
    hello = _make_track("Hello", "Adele", track_id="4sPmO7WMQUAf45kwMOtONw")
    halo = _make_track("Halo", "Beyoncé", track_id="4JehYebiI9JE8sR8MisGVb")
    tracks: _Tracks = {("Hello", "Adele"): hello, ("Halo", "Beyoncé"): halo}
    fake = _FakeSpotify(_make_library(_make_playlist("Gym")), tracks)
    songs = [
        SongRef(url="https://open.spotify.com/track/4sPmO7WMQUAf45kwMOtONw?si=a"),
        SongRef(url="spotify:track:4JehYebiI9JE8sR8MisGVb"),
    ]
    result = _make_service(fake).run_action("add", "Gym", songs)

    assert result.error is None
    assert fake.searches == []
    assert fake.reads == ["4sPmO7WMQUAf45kwMOtONw", "4JehYebiI9JE8sR8MisGVb"]
    assert [song.name for song in result.items[0].songs] == ["Hello", "Halo"]


def test_add_bad_url() -> None:
    """A url with no Spotify track id is a warning. Nothing is read or sent."""
    fake = _FakeSpotify(_make_library(_make_playlist("Gym")))
    songs = [SongRef(url="https://example.com/hello")]
    result = _make_service(fake).run_action("add", "Gym", songs)

    assert result.warnings == [
        "No song on Spotify matches 'https://example.com/hello'. It was not added."
    ]
    assert fake.reads == []
    assert fake.changes == []


def test_add_unknown_id() -> None:
    """An id Spotify doesn't know is an error. Nothing is added."""
    fake = _FakeSpotify(_make_library(_make_playlist("Gym")))
    songs = [SongRef(url="spotify:track:0000000000000000000000")]
    result = _make_service(fake).run_action("add", "Gym", songs)

    assert result.error == "spotify failed: HTTP 404: Not found"
    assert fake.changes == []


def test_add_in_groups() -> None:
    """More songs than one call holds are sent in groups."""
    tracks: _Tracks = {(name, None): _make_track(name) for name in ("A", "B", "C")}
    fake = _FakeSpotify(_make_library(_make_playlist("Gym")), tracks)
    songs = [SongRef(title=name) for name in ("A", "B", "C")]
    result = _make_service(fake).run_action("add", "Gym", songs)

    assert result.error is None
    assert [body for _, _, body in fake.changes] == [
        {"uris": ["spotify:track:A-Artist", "spotify:track:B-Artist"]},
        {"uris": ["spotify:track:C-Artist"]},
    ]
    assert result.items[0].song_count == 6


def test_add_group_fails() -> None:
    """A failed group is an error. The songs already added are listed."""
    tracks: _Tracks = {(name, None): _make_track(name) for name in ("A", "B", "C")}
    replies = _make_library(_make_playlist("Gym"))
    failure = ProviderError("spotify", "HTTP 500: Server error")
    replies["POST /playlists/gym/items"] = [None, failure]
    fake = _FakeSpotify(replies, tracks)
    songs = [SongRef(title=name) for name in ("A", "B", "C")]
    result = _make_service(fake).run_action("add", "Gym", songs)

    assert result.error == "spotify failed: HTTP 500: Server error"
    assert [song.name for song in result.items[0].songs] == ["A", "B"]
    assert result.items[0].song_count == 5


def test_add_followed_playlist() -> None:
    """Add only changes playlists the user owns. Nothing is searched or sent."""
    fake = _FakeSpotify(_make_library(_make_playlist("Hits", owner="spotify")))
    songs = [SongRef(title="Hello", artist="Adele")]
    result = _make_service(fake).run_action("add", "Hits", songs)

    assert result.error == "No playlist matches 'Hits'. The user's own playlists: none."
    assert fake.searches == []
    assert fake.changes == []


def test_remove() -> None:
    """Remove matches a title in the playlist, ignoring case. Each URI is sent once."""
    replies = _make_library(_make_playlist("Gym"))
    rows = [_make_row("Run"), _make_row("Lift"), _make_row("Run")]
    replies["/playlists/gym/items"] = _make_page(rows)
    fake = _FakeSpotify(replies)
    result = _make_service(fake).run_action("remove", "Gym", [SongRef(title="run")])

    assert result.error is None
    assert result.warnings == []
    playlist = result.items[0]
    assert playlist.action == "removed"
    assert [song.name for song in playlist.songs] == ["Run"]
    assert playlist.song_count == 1
    body = {"items": [{"uri": "spotify:track:Run-Artist"}]}
    assert fake.changes == [("DELETE", "/playlists/gym/items", body)]
    assert fake.searches == []


_STAND_BY_ME_ID = "3SdTKo2uVsxFblQjpScoHy"


@pytest.mark.parametrize(
    ("song", "removed"),
    [
        (SongRef(title="Stand by Me"), True),
        (SongRef(title="stand by me", artist="ben e. king"), True),
        (SongRef(title="Stand by Me", artist="Oasis"), False),
        (SongRef(url=f"spotify:track:{_STAND_BY_ME_ID}"), True),
        (SongRef(url=f"https://open.spotify.com/track/{_STAND_BY_ME_ID}"), True),
        (SongRef(url="https://example.com/stand-by-me"), False),
    ],
)
def test_remove_song_forms(song: SongRef, removed: bool) -> None:
    """Remove takes a title, a title and artist, a URI or a url."""
    track = _make_track("Stand by Me", "Ben E. King", _STAND_BY_ME_ID)
    replies = _make_library(_make_playlist("Gym"))
    replies["/playlists/gym/items"] = _make_page([{"is_local": False, "item": track}])
    fake = _FakeSpotify(replies)
    _make_service(fake).run_action("remove", "Gym", [song])

    body = {"items": [{"uri": f"spotify:track:{_STAND_BY_ME_ID}"}]}
    expected = [("DELETE", "/playlists/gym/items", body)] if removed else []
    assert fake.changes == expected


def test_remove_two_matches() -> None:
    """A title two songs share is a warning. Adding the artist picks one."""
    replies = _make_library(_make_playlist("Gym"))
    rows = [_make_row("Halo", "Beyoncé"), _make_row("Halo", "Depeche Mode")]
    replies["/playlists/gym/items"] = _make_page(rows)
    fake = _FakeSpotify(replies)
    songs = [SongRef(title="Halo"), SongRef(title="Halo", artist="Beyoncé")]
    result = _make_service(fake).run_action("remove", "Gym", songs)

    assert result.warnings == [
        "2 songs in 'Gym' match 'Halo': Halo by Beyoncé; Halo by Depeche Mode. "
        "None was removed. Ask the user which one."
    ]
    body = {"items": [{"uri": "spotify:track:Halo-Beyoncé"}]}
    assert fake.changes == [("DELETE", "/playlists/gym/items", body)]


def test_remove_song_not_in_playlist() -> None:
    """A song not in the playlist is a warning. It is never searched or sent."""
    replies = _make_library(_make_playlist("Gym"))
    replies["/playlists/gym/items"] = _make_page([_make_row("Run")])
    tracks: _Tracks = {("Hello", "Adele"): _make_track("Hello", "Adele")}
    fake = _FakeSpotify(replies, tracks)
    songs = [SongRef(title="Hello", artist="Adele")]
    result = _make_service(fake).run_action("remove", "Gym", songs)

    assert result.error is None
    assert result.warnings == [
        "No song in 'Gym' matches 'Hello by Adele'. It was not removed."
    ]
    assert result.items[0].songs == []
    assert result.items[0].song_count == 3
    assert fake.searches == []
    assert fake.changes == []


@pytest.mark.parametrize(
    ("action", "playlist", "songs", "description", "error"),
    [
        ("create", None, None, None, "create needs a playlist name."),
        ("add", "Gym", None, None, "add needs songs."),
        ("add", "Gym", [SongRef(artist="Adele")], None, _NO_TITLE),
        ("remove", "Gym", [SongRef(title=" ")], None, _NO_TITLE),
        ("show", "Gym", [SongRef(title="Run")], None, "songs are not for show."),
        (
            "add",
            "Gym",
            [SongRef(title="Run")],
            "Mellow",
            "description is only for create.",
        ),
    ],
)
def test_bad_arguments(
    action: str,
    playlist: str | None,
    songs: list[SongRef] | None,
    description: str | None,
    error: str,
) -> None:
    """Arguments that don't fit the action are an error. Nothing is sent."""
    fake = _FakeSpotify({})
    result = _make_service(fake).run_action(action, playlist, songs, description)
    assert result.error == error
    assert fake.calls == []


def test_tool_takes_song_dicts() -> None:
    """The tool turns the model's song dicts into songs."""
    tracks: _Tracks = {("Hello", "Adele"): _make_track("Hello", "Adele")}
    fake = _FakeSpotify(_make_library(_make_playlist("Gym")), tracks)
    manage_playlist = build_playlist_tools(_make_service(fake))[0]
    reply = manage_playlist(
        action="add", playlist="Gym", songs=[{"title": "Hello", "artist": "Adele"}]
    )

    assert json.loads(reply)["error"] is None
    assert fake.searches == [("Hello", "Adele")]


def test_tool_rejects_bad_song() -> None:
    """A song field of the wrong type is rejected before Spotify is called."""
    fake = _FakeSpotify({})
    manage_playlist = build_playlist_tools(_make_service(fake))[0]
    with pytest.raises(ValidationError):
        manage_playlist(action="add", playlist="Gym", songs=[{"title": 5}])
    assert fake.calls == []

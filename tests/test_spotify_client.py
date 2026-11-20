"""Tests for SpotifyClient, with a fake Spotify and no network."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from src.adapters.spotify import SpotifyClient
from src.config import Settings
from src.core.errors import ProviderError

_TOKEN_URL = "https://accounts.test/api/token"
_API_URL = "https://api.test/v1"


class _FakeSpotify:
    """Answers token calls itself, and API calls from a list of replies."""

    def __init__(self, replies: list[httpx.Response], token_ok: bool = True) -> None:
        """Set up the fake.

        Args:
            replies: The API replies, in order.
            token_ok: Whether the token endpoint accepts the refresh token.
        """
        self.replies = replies
        self.token_ok = token_ok
        self.token_calls = 0
        self.api_calls: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer one request."""
        if str(request.url) == _TOKEN_URL:
            self.token_calls += 1
            if not self.token_ok:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={"access_token": f"token-{self.token_calls}", "expires_in": 3600},
            )
        self.api_calls.append(request)
        return self.replies.pop(0)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Build settings with a temp user env folder and fake Spotify URLs."""
    return Settings().model_copy(
        update={
            "user_env_dir": tmp_path,
            "spotify_client_id": "client-id",
            "spotify_client_secret": SecretStr("client-secret"),
            "spotify_token_url": _TOKEN_URL,
            "spotify_api_url": _API_URL,
            "http_max_retry_wait_s": 1.0,
        }
    )


def _make_client(
    settings: Settings, fake: _FakeSpotify, env_text: str | None = None
) -> SpotifyClient:
    """Write alice's env file with mode 0600 and return her client.

    Args:
        settings: The test settings.
        fake: The fake Spotify that answers.
        env_text: The env file's text. None means a valid refresh token.
    """
    path = settings.user_env_dir / "alice.env"
    path.write_text("SPOTIFY_REFRESH_TOKEN=refresh\n" if env_text is None else env_text)
    path.chmod(0o600)
    http = httpx.Client(transport=httpx.MockTransport(fake.handle))
    return SpotifyClient(settings, "alice", http)


def _make_error(status: int, message: str, reason: str | None = None) -> httpx.Response:
    """Return an error reply shaped like Spotify's."""
    error: dict[str, str | int] = {"status": status, "message": message}
    if reason:
        error["reason"] = reason
    return httpx.Response(status, json={"error": error})


def test_token_renewed_once(settings: Settings) -> None:
    """Two calls share one access token."""
    fake = _FakeSpotify(
        [httpx.Response(200, json={"n": 1}), httpx.Response(200, json={"n": 2})]
    )
    client = _make_client(settings, fake)
    assert client.send_request("GET", "/me/player") == {"n": 1}
    assert client.send_request("GET", "/me/player") == {"n": 2}
    assert fake.token_calls == 1
    assert fake.api_calls[0].headers["Authorization"] == "Bearer token-1"
    assert str(fake.api_calls[0].url) == f"{_API_URL}/me/player"


def test_401_renews_and_retries(settings: Settings) -> None:
    """An expired token is renewed, and the call is sent again."""
    fake = _FakeSpotify(
        [
            _make_error(401, "The access token expired"),
            httpx.Response(200, json={"ok": True}),
        ]
    )
    client = _make_client(settings, fake)
    assert client.send_request("GET", "/me/player") == {"ok": True}
    assert fake.token_calls == 2
    assert fake.api_calls[1].headers["Authorization"] == "Bearer token-2"


def test_401_twice_asks_to_log_in(settings: Settings) -> None:
    """A second 401 asks the user to log in again."""
    fake = _FakeSpotify([_make_error(401, "Bad token"), _make_error(401, "Bad token")])
    client = _make_client(settings, fake)
    with pytest.raises(ProviderError, match="spotify_login.py"):
        client.send_request("GET", "/me/player")


def test_no_refresh_token(settings: Settings) -> None:
    """Without a refresh token, the user is asked to log in. Nothing is sent."""
    fake = _FakeSpotify([])
    client = _make_client(settings, fake, env_text="OTHER=1\n")
    with pytest.raises(ProviderError, match="spotify_login.py"):
        client.send_request("GET", "/me/player")
    assert fake.token_calls == 0


def test_token_refused(settings: Settings) -> None:
    """A refresh token Spotify refuses asks the user to log in again."""
    fake = _FakeSpotify([], token_ok=False)
    client = _make_client(settings, fake)
    with pytest.raises(ProviderError, match="spotify_login.py"):
        client.send_request("GET", "/me/player")


def test_open_user_env_refused(settings: Settings) -> None:
    """An env file others can read is refused."""
    fake = _FakeSpotify([])
    client = _make_client(settings, fake)
    (settings.user_env_dir / "alice.env").chmod(0o644)
    with pytest.raises(ProviderError, match="0600"):
        client.send_request("GET", "/me/player")


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (
            _make_error(404, "Player command failed", "NO_ACTIVE_DEVICE"),
            "no active device",
        ),
        (_make_error(403, "Player command failed", "PREMIUM_REQUIRED"), "Premium"),
        (_make_error(403, "Insufficient client scope"), "spotify_login.py"),
        (
            _make_error(403, "Restriction violated", "UNKNOWN"),
            "HTTP 403: Restriction violated",
        ),
        (httpx.Response(500, text="oops"), "HTTP 500"),
    ],
)
def test_error_messages(
    settings: Settings, reply: httpx.Response, expected: str
) -> None:
    """Each error reply becomes a clear message."""
    client = _make_client(settings, _FakeSpotify([reply]))
    with pytest.raises(ProviderError, match=expected):
        client.send_request("PUT", "/me/player/pause")


def test_short_rate_limit_retries(settings: Settings) -> None:
    """A 429 with a short wait is sent again."""
    fake = _FakeSpotify(
        [
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(200, json={"ok": True}),
        ]
    )
    client = _make_client(settings, fake)
    assert client.send_request("GET", "/me/player") == {"ok": True}
    assert len(fake.api_calls) == 2


def test_long_rate_limit_fails(settings: Settings) -> None:
    """A 429 with a long wait fails at once."""
    fake = _FakeSpotify([httpx.Response(429, headers={"Retry-After": "3600"})])
    client = _make_client(settings, fake)
    with pytest.raises(ProviderError, match="rate limited"):
        client.send_request("GET", "/me/player")
    assert len(fake.api_calls) == 1


def test_no_content_returns_none(settings: Settings) -> None:
    """A 204 reply returns None."""
    client = _make_client(settings, _FakeSpotify([httpx.Response(204)]))
    assert client.send_request("PUT", "/me/player/pause") is None


def _make_track(name: str, *artists: str) -> dict[str, object]:
    """Return a search result shaped like Spotify's."""
    return {"name": name, "artists": [{"name": artist} for artist in artists]}


def test_find_track(settings: Settings) -> None:
    """With no artist, find_track returns the top song."""
    items = [_make_track("Hello (Live)", "Adele"), _make_track("Hello", "Adele")]
    fake = _FakeSpotify([httpx.Response(200, json={"tracks": {"items": items}})])
    client = _make_client(settings, fake)
    track = client.find_track("Hello Adele")
    assert track is not None
    assert track["name"] == "Hello (Live)"
    params = fake.api_calls[0].url.params
    assert params["q"] == "Hello Adele"
    limit = str(settings.spotify_search_limit)
    assert (params["type"], params["limit"]) == ("track", limit)


def test_find_track_prefers_exact_match(settings: Settings) -> None:
    """With an artist, the same title by that first artist beats the top song."""
    items = [
        _make_track("Pink Moon", "AURORA", "Nick Drake"),
        _make_track("Pink Moon - Remastered", "Nick Drake"),
        _make_track("pink moon", "nick drake"),
    ]
    fake = _FakeSpotify([httpx.Response(200, json={"tracks": {"items": items}})])
    track = _make_client(settings, fake).find_track("Pink Moon", "Nick Drake")
    assert track == items[2]


def test_find_track_falls_back_to_top(settings: Settings) -> None:
    """With no exact match, find_track returns the top song."""
    items = [_make_track("Tyrone - Live", "Erykah Badu"), _make_track("Tyrone", "X")]
    fake = _FakeSpotify([httpx.Response(200, json={"tracks": {"items": items}})])
    track = _make_client(settings, fake).find_track("Tyrone", "Erykah Badu")
    assert track == items[0]


def test_find_track_no_match(settings: Settings) -> None:
    """find_track returns None when nothing matches."""
    fake = _FakeSpotify([httpx.Response(200, json={"tracks": {"items": []}})])
    assert _make_client(settings, fake).find_track("zzzz") is None


def test_find_track_by_field(settings: Settings) -> None:
    """With an artist, find_track searches the title and artist by field."""
    fake = _FakeSpotify([httpx.Response(200, json={"tracks": {"items": []}})])
    _make_client(settings, fake).find_track("Bohemian Rhapsody", "Queen")
    params = fake.api_calls[0].url.params
    assert params["q"] == "track:Bohemian Rhapsody artist:Queen"


def test_find_artist_prefers_exact_match(settings: Settings) -> None:
    """An artist with the same name, ignoring case, beats the top artist."""
    items = [{"name": "Eason Chan Tribute"}, None, {"name": "EASON CHAN"}]
    fake = _FakeSpotify([httpx.Response(200, json={"artists": {"items": items}})])
    artist = _make_client(settings, fake).find_artist("Eason Chan")
    assert artist == {"name": "EASON CHAN"}
    params = fake.api_calls[0].url.params
    assert (params["q"], params["type"]) == ("Eason Chan", "artist")


def test_find_artist_falls_back_to_top(settings: Settings) -> None:
    """With no exact match, find_artist returns the top artist."""
    items = [{"name": "陳奕迅"}, {"name": "Eason Chan Tribute"}]
    fake = _FakeSpotify([httpx.Response(200, json={"artists": {"items": items}})])
    assert _make_client(settings, fake).find_artist("Eason") == items[0]


def test_find_artist_no_match(settings: Settings) -> None:
    """find_artist returns None when nothing matches."""
    fake = _FakeSpotify([httpx.Response(200, json={"artists": {"items": []}})])
    assert _make_client(settings, fake).find_artist("zzzz") is None


def test_find_album(settings: Settings) -> None:
    """find_album returns the top album."""
    items = [{"name": "U87"}, {"name": "U87 (Live)"}]
    fake = _FakeSpotify([httpx.Response(200, json={"albums": {"items": items}})])
    assert _make_client(settings, fake).find_album("U87 Eason Chan") == items[0]
    params = fake.api_calls[0].url.params
    assert (params["q"], params["type"]) == ("U87 Eason Chan", "album")


def test_find_album_no_match(settings: Settings) -> None:
    """find_album returns None when nothing matches."""
    fake = _FakeSpotify([httpx.Response(200, json={"albums": {"items": [None]}})])
    assert _make_client(settings, fake).find_album("zzzz") is None


def test_read_track(settings: Settings) -> None:
    """read_track gets one track by its id."""
    fake = _FakeSpotify([httpx.Response(200, json={"name": "Hello"})])
    track = _make_client(settings, fake).read_track("4sPmO7WMQUAf45kwMOtONw")
    assert track == {"name": "Hello"}
    assert fake.api_calls[0].url.path.endswith("/tracks/4sPmO7WMQUAf45kwMOtONw")

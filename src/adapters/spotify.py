"""Spotify Web API: calls made as one user, such as playback and playlists."""

import logging
import time
from collections.abc import Mapping
from typing import Literal

import httpx

from agent.skill_scripts import read_user_env
from src.config import Settings
from src.core.errors import ProviderError, guard_parsing
from src.core.schema import JsonObject

logger = logging.getLogger(__name__)


class SpotifyClient:
    """Calls Spotify as one user. Caches nothing, since playback and
    playlists change all the time."""

    def __init__(self, settings: Settings, user_id: str, http: httpx.Client) -> None:
        """Set up the client.

        Args:
            settings: Application settings.
            user_id: Whose Spotify. Picks the user's env file.
            http: Sends the requests. The caller sets its timeout.
        """
        self.source = "spotify"
        self._settings = settings
        self._user_id = user_id
        self._http = http
        self._access_token: str | None = None
        self._expires_at = 0.0

    def send_request(
        self,
        method: str,
        path: str,
        params: Mapping[str, str | int] | None = None,
        body: JsonObject | None = None,
    ) -> JsonObject | None:
        """Call the Web API as the user.

        Gets a new access token when needed. Retries once after a 401, and
        once after a 429 whose wait is short enough.

        Args:
            method: The HTTP method, such as "GET".
            path: The path after the API URL, such as "/me/player".
            params: Query values.
            body: The JSON body.

        Returns:
            The JSON reply, or None if Spotify sent no JSON.

        Raises:
            ProviderError: The call failed. The message is safe to show.
        """
        if self._access_token is None or time.monotonic() >= self._expires_at:
            self._renew_access_token()
        response = self._send_once(method, path, params, body)
        if response.status_code == httpx.codes.UNAUTHORIZED:
            self._renew_access_token()
            response = self._send_once(method, path, params, body)
        elif response.status_code == httpx.codes.TOO_MANY_REQUESTS:
            wait = self._read_retry_after(response)
            if wait is not None:
                time.sleep(wait)
                response = self._send_once(method, path, params, body)
        self._check_response(response)

        content_type = response.headers.get("content-type", "")
        if not response.content or "json" not in content_type:
            return None
        with guard_parsing(self.source):
            reply = response.json()
        if not isinstance(reply, dict):
            raise ProviderError(self.source, "unexpected response")
        return reply

    def find_track(self, title: str, artist: str | None = None) -> JsonObject | None:
        """Return Spotify's best song for a search, or None if nothing matches.

        With an artist, a result with the same title whose first artist is
        that artist wins, ignoring case. Otherwise the top result wins.

        Args:
            title: The song title. With no artist, any search text, such as
                "Hello Adele".
            artist: The artist. When given, the title and artist are searched
                by field.

        Returns:
            Spotify's track object.

        Raises:
            ProviderError: The call failed.
        """
        query = f"track:{title} artist:{artist}" if artist else title
        items = self._search(query, "track")
        if not items:
            return None
        with guard_parsing(self.source):
            if artist:
                wanted = (title.casefold(), artist.casefold())
                for item in items:
                    name = item["name"].casefold()
                    if (name, item["artists"][0]["name"].casefold()) == wanted:
                        return item
        return items[0]

    def find_artist(self, name: str) -> JsonObject | None:
        """Return Spotify's best artist for a search, or None if nothing matches.

        An artist with the same name wins, ignoring case. Otherwise the top
        result wins.

        Args:
            name: The artist name.

        Returns:
            Spotify's artist object.

        Raises:
            ProviderError: The call failed.
        """
        items = self._search(name, "artist")
        with guard_parsing(self.source):
            for item in items:
                if item["name"].casefold() == name.casefold():
                    return item
        return items[0] if items else None

    def find_album(self, query: str) -> JsonObject | None:
        """Return Spotify's top album for a search, or None if nothing matches.

        Args:
            query: Any search text, such as "U87 Eason Chan".

        Returns:
            Spotify's album object.

        Raises:
            ProviderError: The call failed.
        """
        items = self._search(query, "album")
        return items[0] if items else None

    def read_track(self, track_id: str) -> JsonObject:
        """Return Spotify's track object for a track id.

        Args:
            track_id: The Spotify track id.

        Returns:
            Spotify's track object.

        Raises:
            ProviderError: The call failed, as for an unknown id.
        """
        reply = self.send_request("GET", f"/tracks/{track_id}")
        if reply is None:
            raise ProviderError(self.source, "unexpected response")
        return reply

    def _search(
        self, query: str, item_type: Literal["track", "artist", "album"]
    ) -> list[JsonObject]:
        """Search the catalog for one type of entry.

        Args:
            query: The search text.
            item_type: What to search for.

        Returns:
            The results, best first.

        Raises:
            ProviderError: The call failed.
        """
        params: dict[str, str | int] = {
            "q": query,
            "type": item_type,
            "limit": self._settings.spotify_search_limit,
        }
        reply = self.send_request("GET", "/search", params)
        with guard_parsing(self.source):
            items = (reply or {})[f"{item_type}s"]["items"]
            # Spotify sometimes puts null in the list.
            return [item for item in items if item]

    def _renew_access_token(self) -> None:
        """Swap the user's refresh token for a new access token.

        Reads the user's env file each time, so a new login needs no restart.

        Raises:
            ProviderError: The user isn't logged in, or Spotify refused the
                refresh token.
        """
        settings = self._settings
        client_id = settings.spotify_client_id
        secret = settings.spotify_client_secret
        if not (client_id and secret):
            raise ProviderError(
                self.source,
                "SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET must be set in .env.",
            )
        try:
            user_env = read_user_env(settings.user_env_dir, self._user_id)
        except ValueError as exc:
            raise ProviderError(self.source, str(exc)) from exc
        refresh_token = user_env.get("SPOTIFY_REFRESH_TOKEN")
        if not refresh_token:
            raise self._build_login_error()

        try:
            response = self._http.post(
                settings.spotify_token_url,
                data={"grant_type": "refresh_token", "refresh_token": refresh_token},
                auth=(client_id, secret.get_secret_value()),
            )
        except httpx.HTTPError as exc:
            # httpx's message can hold the URL.
            raise ProviderError(self.source, "network error") from exc
        if response.is_error:
            raise self._build_login_error()

        with guard_parsing(self.source):
            token = response.json()
            self._access_token = token["access_token"]
            self._expires_at = time.monotonic() + token["expires_in"]
        if token.get("refresh_token", refresh_token) != refresh_token:
            logger.warning(
                "Spotify sent a new refresh token. Run spotify_login.py again "
                "and update SPOTIFY_REFRESH_TOKEN in .user_env/<user_id>.env."
            )

    def _send_once(
        self,
        method: str,
        path: str,
        params: Mapping[str, str | int] | None,
        body: JsonObject | None,
    ) -> httpx.Response:
        """Send one request with the current access token.

        Raises:
            ProviderError: The request timed out or the network failed.
        """
        url = f"{self._settings.spotify_api_url.rstrip('/')}{path}"
        try:
            return self._http.request(
                method,
                url,
                params=params,
                json=body,
                headers={"Authorization": f"Bearer {self._access_token}"},
            )
        except httpx.TimeoutException as exc:
            raise ProviderError(self.source, "timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(self.source, "network error") from exc

    def _read_retry_after(self, response: httpx.Response) -> float | None:
        """Return the seconds Spotify asks to wait, or None if it's too long."""
        try:
            wait = float(response.headers.get("Retry-After", ""))
        except ValueError:
            return None
        if 0 <= wait <= self._settings.http_max_retry_wait_s:
            return wait
        return None

    def _check_response(self, response: httpx.Response) -> None:
        """Turn an error reply into a ProviderError the model can act on.

        Raises:
            ProviderError: The reply is an error.
        """
        if response.is_success:
            return
        status = response.status_code
        error = self._read_error(response)
        reason = error.get("reason")
        message = str(error.get("message") or response.reason_phrase)

        if status == httpx.codes.UNAUTHORIZED:
            raise self._build_login_error()
        if reason == "NO_ACTIVE_DEVICE":
            raise ProviderError(
                self.source,
                "no active device. Ask the user to open Spotify on a device first.",
            )
        if reason == "PREMIUM_REQUIRED":
            raise ProviderError(self.source, "this needs Spotify Premium.")
        if status == httpx.codes.FORBIDDEN and "scope" in message.lower():
            raise self._build_login_error()
        if status == httpx.codes.TOO_MANY_REQUESTS:
            raise ProviderError(self.source, "rate limited. Try again later.")
        raise ProviderError(self.source, f"HTTP {status}: {message}")

    @staticmethod
    def _read_error(response: httpx.Response) -> JsonObject:
        """Return the `error` object of an error reply, or {} if it has none."""
        try:
            error = response.json().get("error")
        except (ValueError, AttributeError):
            return {}
        return error if isinstance(error, dict) else {}

    def _build_login_error(self) -> ProviderError:
        """Return the error that asks the user to log in to Spotify again."""
        return ProviderError(
            self.source,
            "the user is not logged in, or the login lacks a scope. Ask them to "
            "run spotify_login.py, as step 2 of skills/build-music-profile/"
            "SKILL.md says.",
        )

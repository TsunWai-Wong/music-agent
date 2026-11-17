# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""Get a Spotify refresh token for the build-music-profile skill.

Run it once, by hand. It opens the Spotify login page, catches the redirect
on a local server and prints the refresh token to paste into the user's
`.user_env/<user_id>.env`.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import httpx


class _CallbackServer(HTTPServer):
    """A local server that keeps the query values of Spotify's redirect."""

    def __init__(self, address: tuple[str, int], callback_path: str) -> None:
        """Bind the server.

        Args:
            address: Host and port from the redirect URI.
            callback_path: Path from the redirect URI, like "/callback".
        """
        super().__init__(address, _CallbackHandler)
        self.callback_path = callback_path
        self.params: dict[str, str] | None = None


class _CallbackHandler(BaseHTTPRequestHandler):
    """Store the redirect's query values on the server."""

    server: _CallbackServer

    def do_GET(self) -> None:
        """Answer one browser request."""
        url = urlparse(self.path)
        if url.path != self.server.callback_path:
            self.send_error(404)
            return
        self.server.params = {
            key: values[0] for key, values in parse_qs(url.query).items()
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Spotify login done. You can close this tab.")

    def log_message(self, format: str, *args: object) -> None:
        """Skip request logs, so the one-time code is not printed."""


def _read_env(names: list[str]) -> dict[str, str]:
    """Read the env vars the login needs.

    Exits with code 2 if any are missing or empty.

    Args:
        names: Env var names to read.

    Returns:
        Each name mapped to its value.
    """
    missing = [name for name in names if not os.environ.get(name)]
    if missing:
        print(f"Missing env vars: {', '.join(missing)}", file=sys.stderr)
        sys.exit(2)
    return {name: os.environ[name] for name in names}


def _build_auth_url(
    auth_url: str, client_id: str, redirect_uri: str, scopes: list[str], state: str
) -> str:
    """Build the Spotify login page URL.

    Args:
        auth_url: Spotify's authorize endpoint.
        client_id: The app's client id.
        redirect_uri: Where Spotify sends the browser back to.
        scopes: Spotify scopes to ask for.
        state: A random value that the redirect must echo back.

    Returns:
        The full URL to open in the browser.
    """
    query = urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": " ".join(scopes),
            "state": state,
        }
    )
    return f"{auth_url}?{query}"


def _wait_for_callback(redirect_uri: str, login_url: str) -> dict[str, str]:
    """Open the login page and wait for Spotify's redirect.

    Args:
        redirect_uri: The redirect URI set in the Spotify dashboard.
        login_url: The login page URL to open.

    Returns:
        The redirect's query values, such as `code` and `state`.
    """
    redirect = urlparse(redirect_uri)
    if redirect.hostname is None or redirect.port is None:
        sys.exit(f"SPOTIFY_REDIRECT_URI needs a host and a port: {redirect_uri}")

    with _CallbackServer((redirect.hostname, redirect.port), redirect.path) as server:
        print(
            f"Opening the Spotify login. If no browser opens, visit:\n{login_url}",
            file=sys.stderr,
        )
        webbrowser.open(login_url)
        while server.params is None:
            server.handle_request()
        return server.params


def _exchange_code(
    token_url: str, client_id: str, client_secret: str, code: str, redirect_uri: str
) -> str:
    """Swap the one-time code for tokens.

    Args:
        token_url: Spotify's token endpoint.
        client_id: The app's client id.
        client_secret: The app's client secret.
        code: The one-time code from the redirect.
        redirect_uri: The same redirect URI used for the login.

    Returns:
        The refresh token.
    """
    response = httpx.post(
        token_url,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        },
        auth=(client_id, client_secret),
    )
    if response.is_error:
        sys.exit(f"Token request failed ({response.status_code}): {response.text}")
    refresh_token: str = response.json()["refresh_token"]
    return refresh_token


def main() -> None:
    """Run the login and print the refresh token as a `.env` line."""
    parser = argparse.ArgumentParser(description="Get a Spotify refresh token.")
    parser.add_argument(
        "--scopes", nargs="+", required=True, help="Spotify scopes, like user-top-read."
    )
    args = parser.parse_args()

    env = _read_env(
        [
            "SPOTIFY_CLIENT_ID",
            "SPOTIFY_CLIENT_SECRET",
            "SPOTIFY_REDIRECT_URI",
            "SPOTIFY_AUTH_URL",
            "SPOTIFY_TOKEN_URL",
        ]
    )
    state = secrets.token_urlsafe()
    login_url = _build_auth_url(
        env["SPOTIFY_AUTH_URL"],
        env["SPOTIFY_CLIENT_ID"],
        env["SPOTIFY_REDIRECT_URI"],
        args.scopes,
        state,
    )
    params = _wait_for_callback(env["SPOTIFY_REDIRECT_URI"], login_url)
    if params.get("state") != state:
        sys.exit("Spotify login failed: the state does not match.")
    if "code" not in params:
        sys.exit(f"Spotify login failed: {params.get('error', 'no code returned')}.")

    refresh_token = _exchange_code(
        env["SPOTIFY_TOKEN_URL"],
        env["SPOTIFY_CLIENT_ID"],
        env["SPOTIFY_CLIENT_SECRET"],
        params["code"],
        env["SPOTIFY_REDIRECT_URI"],
    )
    print(f"SPOTIFY_REFRESH_TOKEN={refresh_token}")


if __name__ == "__main__":
    main()

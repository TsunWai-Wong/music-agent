# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""Print the user's Spotify taste as memory facts.

Reads the top artists and tracks for the last 4 weeks and the last year,
turns them into short facts and prints them as JSON. Logs go to stderr.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from typing import Any

import httpx

type JsonObject = dict[str, Any]


def _read_env(names: list[str]) -> dict[str, str]:
    """Read the env vars the script needs.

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


def _fetch_access_token(
    token_url: str, client_id: str, client_secret: str, refresh_token: str
) -> str:
    """Swap the refresh token for an access token.

    Args:
        token_url: Spotify's token endpoint.
        client_id: The app's client id.
        client_secret: The app's client secret.
        refresh_token: The user's refresh token.

    Returns:
        The access token.
    """
    response = httpx.post(
        token_url,
        data={"grant_type": "refresh_token", "refresh_token": refresh_token},
        auth=(client_id, client_secret),
    )
    if response.is_error:
        sys.exit(f"Token request failed ({response.status_code}): {response.text}")
    token = response.json()
    if token.get("refresh_token", refresh_token) != refresh_token:
        print(
            "Warning: Spotify sent a new refresh token. Run spotify_login.py "
            "again and update SPOTIFY_REFRESH_TOKEN in .user_env/<user_id>.env.",
            file=sys.stderr,
        )
    access_token: str = token["access_token"]
    return access_token


def _get_json(
    client: httpx.Client, path: str, params: dict[str, str | int]
) -> JsonObject:
    """Make one GET request. On HTTP 429, wait and retry once.

    Args:
        client: A client with the API URL and token set.
        path: The API path, like "/me/top/artists".
        params: Query values.

    Returns:
        The response body.
    """
    response = client.get(path, params=params)
    if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
        wait = int(response.headers.get("Retry-After", "0"))
        print(f"Rate limited. Retrying in {wait}s.", file=sys.stderr)
        time.sleep(wait)
        response = client.get(path, params=params)
    if response.is_error:
        sys.exit(f"Spotify request failed ({response.status_code}): {path}")
    body: JsonObject = response.json()
    return body


def _fetch_top(api_url: str, access_token: str, fetch_limit: int) -> JsonObject:
    """Read the top artists and tracks for the short and long term.

    Args:
        api_url: Spotify's Web API URL.
        access_token: A fresh access token.
        fetch_limit: Items to read per call. Spotify allows at most 50.

    Returns:
        Lists like `top["artists"]["long_term"]`.
    """
    top: JsonObject = {"artists": {}, "tracks": {}}
    headers = {"Authorization": f"Bearer {access_token}"}
    with httpx.Client(base_url=api_url, headers=headers) as client:
        for kind in top:
            for time_range in ("short_term", "long_term"):
                page = _get_json(
                    client,
                    f"/me/top/{kind}",
                    {"time_range": time_range, "limit": fetch_limit},
                )
                top[kind][time_range] = page["items"]
    return top


def _make_fact(content: str, memory_type: str) -> JsonObject:
    """Build one fact. Confidence 2 means implied: listening shows taste."""
    return {"content": content, "memory_type": memory_type, "confidence": 2}


def _describe_song(track: JsonObject) -> str:
    """Return a song as `"Title" by Artist`, using the first artist."""
    return f'"{track["name"]}" by {track["artists"][0]["name"]}'


def _dedupe_by_id(items: list[JsonObject]) -> list[JsonObject]:
    """Keep the first item with each id, in order."""
    unique: dict[str, JsonObject] = {}
    for item in items:
        unique.setdefault(item["id"], item)
    return list(unique.values())


def _get_decade(release_date: str) -> str | None:
    """Return a decade like "1990s", or None if the date has no real year."""
    year = release_date[:4]
    if not year.isdigit() or int(year) == 0:
        return None
    return f"{int(year) // 10 * 10}s"


def _pick_top(counts: Counter[str], limit: int) -> list[str]:
    """Return the most common keys. Ties sort by key, so the order is stable."""
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [key for key, _ in ranked[:limit]]


def extract_facts(
    top: JsonObject, artists: int, tracks: int, genres: int, decades: int, rising: int
) -> list[JsonObject]:
    """Turn top artists and tracks into facts. The same input gives the same facts.

    Args:
        top: Lists like `top["artists"]["long_term"]`, as `_fetch_top` returns.
        artists: Long-time favourite artists to keep.
        tracks: Long-time and recent songs to keep, each.
        genres: Genres to keep.
        decades: Decades to keep.
        rising: Rising artists to keep.

    Returns:
        Facts with the fields of `MemoryContent`.
    """
    long_artists = top["artists"]["long_term"]
    short_artists = top["artists"]["short_term"]
    long_tracks = top["tracks"]["long_term"]
    short_tracks = top["tracks"]["short_term"]

    genre_counts = Counter(
        genre
        for artist in _dedupe_by_id(long_artists + short_artists)
        for genre in artist.get("genres", [])
    )
    decade_counts = Counter(
        decade
        for track in _dedupe_by_id(long_tracks + short_tracks)
        if (decade := _get_decade(track["album"].get("release_date", "")))
    )
    long_ids = {artist["id"] for artist in long_artists}
    rising_artists = [a for a in short_artists if a["id"] not in long_ids]

    facts = [
        *(
            _make_fact(f"Long-time favourite artist: {a['name']}.", "profile")
            for a in long_artists[:artists]
        ),
        *(
            _make_fact(f"Long-time favourite song: {_describe_song(t)}.", "profile")
            for t in long_tracks[:tracks]
        ),
        *(
            _make_fact(f"Often listens to: {genre}.", "profile")
            for genre in _pick_top(genre_counts, genres)
        ),
        *(
            _make_fact(f"Often listens to music from the {decade}.", "profile")
            for decade in _pick_top(decade_counts, decades)
        ),
        *(
            _make_fact(f"Lately into: {a['name']}.", "current")
            for a in rising_artists[:rising]
        ),
        *(
            _make_fact(f"Lately playing a lot: {_describe_song(t)}.", "current")
            for t in short_tracks[:tracks]
        ),
    ]
    # Two tracks can share a title and artist. Keep one fact per text.
    return list({fact["content"]: fact for fact in facts}.values())


def _parse_count(value: str) -> int:
    """Read a CLI count that is 0 or more."""
    count = int(value)
    if count < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return count


def main() -> None:
    """Read Spotify and print the facts as JSON."""
    parser = argparse.ArgumentParser(description="Print Spotify taste facts as JSON.")
    parser.add_argument(
        "--fetch-limit",
        type=_parse_count,
        required=True,
        help="Items per Spotify call, at most 50.",
    )
    for name, help_text in [
        ("--artists", "Long-time favourite artists to keep."),
        ("--tracks", "Long-time and recent songs to keep, each."),
        ("--genres", "Genres to keep."),
        ("--decades", "Decades to keep."),
        ("--rising", "Rising artists to keep."),
    ]:
        parser.add_argument(name, type=_parse_count, required=True, help=help_text)
    args = parser.parse_args()

    env = _read_env(
        [
            "SPOTIFY_CLIENT_ID",
            "SPOTIFY_CLIENT_SECRET",
            "SPOTIFY_REFRESH_TOKEN",
            "SPOTIFY_TOKEN_URL",
            "SPOTIFY_API_URL",
        ]
    )
    access_token = _fetch_access_token(
        env["SPOTIFY_TOKEN_URL"],
        env["SPOTIFY_CLIENT_ID"],
        env["SPOTIFY_CLIENT_SECRET"],
        env["SPOTIFY_REFRESH_TOKEN"],
    )
    top = _fetch_top(env["SPOTIFY_API_URL"], access_token, args.fetch_limit)
    facts = extract_facts(
        top, args.artists, args.tracks, args.genres, args.decades, args.rising
    )
    print(f"Made {len(facts)} facts.", file=sys.stderr)
    print(json.dumps({"source": "spotify", "facts": facts}))


if __name__ == "__main__":
    main()

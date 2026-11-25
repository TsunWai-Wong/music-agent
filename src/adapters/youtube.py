"""YouTube Data API: find videos. One search costs 100 quota units."""

import html
import re
from collections.abc import Sequence

from src.core.cache import Fetched
from src.core.errors import guard_parsing
from src.core.http import HttpClient
from src.core.schema import JsonObject, Video, parse_datetime, parse_int


class YouTubeAdapter:
    """Searches YouTube videos."""

    def __init__(
        self,
        http: HttpClient,
        watch_url: str,
        live_keywords: Sequence[str],
        cover_keywords: Sequence[str],
        official_keywords: Sequence[str],
        other_keywords: Sequence[str],
    ) -> None:
        """Set up the adapter.

        Args:
            http: The client for the API.
            watch_url: The start of video links.
            live_keywords: Title words that mark a live video.
            cover_keywords: Title words that mark a cover.
            official_keywords: Words that mark an official video or channel.
            other_keywords: Title words that mark a video as none of the above,
                such as karaoke or lyrics. They win over the other words.
        """
        self.source = http.source
        self._http = http
        self._watch_url = watch_url
        self._live_keywords = live_keywords
        self._cover_keywords = cover_keywords
        self._official_keywords = official_keywords
        self._other_keywords = other_keywords

    def search_videos(self, query: str, limit: int) -> list[Video]:
        """Search videos and read their views and durations.

        Args:
            query: The search text.
            limit: The maximum number of videos.

        Returns:
            The videos, in YouTube's relevance order.

        Raises:
            ProviderError: The call failed.
        """
        search = self._http.get_json(
            "search",
            {
                "part": "snippet",
                "type": "video",
                "q": query,
                "maxResults": limit,
            },
        )
        with guard_parsing(self._http.source):
            ids = [entry["id"]["videoId"] for entry in search.data.get("items", [])]
        if not ids:
            return []

        details = self._http.get_json(
            "videos",
            {"part": "snippet,statistics,contentDetails", "id": ",".join(ids)},
        )
        with guard_parsing(self._http.source):
            by_id = {entry["id"]: entry for entry in details.data.get("items", [])}
            return [
                self._map_video(by_id[video_id], details)
                for video_id in ids
                if video_id in by_id
            ]

    def _map_video(self, entry: JsonObject, fetched: Fetched) -> Video:
        """Map one video to the schema."""
        snippet = entry["snippet"]
        title = html.unescape(snippet["title"])
        channel = html.unescape(snippet["channelTitle"])
        published = parse_datetime(snippet["publishedAt"])
        if published is None:
            raise ValueError("publishedAt is not a date")
        return Video(
            source=self._http.source,
            url=f"{self._watch_url}?v={entry['id']}",
            fetched_at=fetched.fetched_at,
            title=title,
            channel=channel,
            published=published.date(),
            views=parse_int((entry.get("statistics") or {}).get("viewCount")),
            duration_s=self._parse_duration(
                (entry.get("contentDetails") or {}).get("duration")
            ),
            kind=self._classify_video(title, channel),
            official_channel=self._is_official_channel(channel),
        )

    def _classify_video(self, title: str, channel: str) -> str:
        """Label a video from its title and channel. A best guess only."""
        if self._has_word(title, self._other_keywords):
            return "other"
        if self._has_word(title, self._cover_keywords):
            return "cover"
        if self._has_word(title, self._live_keywords):
            return "live"
        if self._has_word(title, self._official_keywords):
            return "official"
        return "official" if self._is_official_channel(channel) else "other"

    def _is_official_channel(self, channel: str) -> bool:
        """Check a channel name. Words run together, as in "ArtistVEVO"."""
        lowered = channel.lower()
        return any(word.lower() in lowered for word in self._official_keywords)

    @staticmethod
    def _has_word(text: str, words: Sequence[str]) -> bool:
        """Check for words. A Latin word must stand alone, so "live" misses "alive".

        Chinese or Japanese words have no spaces, so they match anywhere.
        """
        for word in words:
            pattern = re.escape(word)
            if word.isascii():
                pattern = rf"(?<![a-z]){pattern}(?![a-z])"
            if re.search(pattern, text, re.IGNORECASE):
                return True
        return False

    @staticmethod
    def _parse_duration(text: str | None) -> int | None:
        """Read an ISO 8601 duration, such as PT4M13S, as seconds."""
        match = re.fullmatch(
            r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", text or ""
        )
        if not match:
            return None
        days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
        return days * 86400 + hours * 3600 + minutes * 60 + seconds

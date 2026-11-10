"""Find live performances and cover versions."""

import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from src.adapters.musicbrainz import MusicBrainzAdapter
from src.adapters.youtube import YouTubeAdapter
from src.config import Settings
from src.core.schema import Cover, ToolResult, Video
from src.services.common import build_result, dedupe_items, pick_limit, try_fetch


def _rank_live(
    video: Video, artist: str, year: int | None
) -> tuple[bool, bool, bool, int]:
    """Sort key: the year in the title, the artist named, official, then views."""
    has_year = not year or str(year) in video.title
    named = artist.casefold() in f"{video.title} {video.channel}".casefold()
    official = video.official_channel or video.channel.casefold() == artist.casefold()
    return (not has_year, not named, not official, -(video.views or 0))


def _merge_covers(covers: Sequence[Cover], videos: Sequence[Video]) -> list[Cover]:
    """Add videos to the covers they show, then list the other videos as covers.

    Args:
        covers: Released covers.
        videos: Videos of covers.

    Returns:
        Released covers with a video first, as YouTube found them popular,
        then the other released covers, then the other videos. One entry per
        artist and title.
    """
    unused = list(videos)
    with_video: list[Cover] = []
    without_video: list[Cover] = []
    for cover in covers:
        performer = cover.artist.casefold()
        video = next(
            (v for v in unused if performer in f"{v.title} {v.channel}".casefold()),
            None,
        )
        if video:
            unused.remove(video)
            with_video.append(cover.model_copy(update={"video_url": video.url}))
        else:
            without_video.append(cover)
    uploads = [
        Cover(
            source=video.source,
            url=video.url,
            fetched_at=video.fetched_at,
            title=video.title,
            artist=video.channel,
            year=video.published.year,
            video_url=video.url,
        )
        for video in unused
    ]
    return dedupe_items(
        [*with_video, *without_video, *uploads],
        lambda cover: (cover.artist.casefold(), cover.title.casefold()),
    )


class PerformanceService:
    """Answers questions about performances of a song."""

    def __init__(
        self,
        youtube: YouTubeAdapter,
        musicbrainz: MusicBrainzAdapter,
        settings: Settings,
    ) -> None:
        """Set up the service.

        Args:
            youtube: The video adapter.
            musicbrainz: The source of released covers.
            settings: The application settings.
        """
        self._youtube = youtube
        self._musicbrainz = musicbrainz
        self._settings = settings

    def find_live(
        self,
        artist: str,
        title: str | None = None,
        year: int | None = None,
        limit: int | None = None,
    ) -> ToolResult[Video]:
        """Find live videos of an artist or a song.

        Args:
            artist: The artist name.
            title: The song title. None means any song.
            year: The year of the performance. Added to the search text.
            limit: The maximum number of videos.

        Returns:
            Only videos that look live and name the song. Videos with the year
            in the title come first, then ones naming the artist, then
            official channels, then the most viewed.
        """
        size = pick_limit(
            limit, self._settings.live_limit, self._settings.result_limit_max
        )
        names = " ".join(part for part in (artist, title) if part)
        words = (names, self._pick_live_word(names), str(year) if year else "")
        query = " ".join(word for word in words if word)
        attempt = try_fetch(
            self._youtube.source,
            lambda: self._youtube.search_videos(
                query, self._settings.youtube_fetch_size
            ),
        )
        wanted = (title or "").casefold()
        videos = [
            video
            for video in attempt.items
            if video.kind == "live" and wanted in video.title.casefold()
        ]
        videos.sort(key=lambda video: _rank_live(video, artist, year))
        return build_result(
            videos[:size],
            [attempt],
            empty_note="No live videos found. Try another spelling of the title, "
            "or web_search.",
        )

    def find_covers(
        self,
        title: str,
        artist: str | None = None,
        limit: int | None = None,
    ) -> ToolResult[Cover]:
        """Find covers of a song, from both sources at once.

        Args:
            title: The song title.
            artist: The original artist. Needed to find the right song.
            limit: The maximum number of covers.

        Returns:
            Released covers from MusicBrainz, oldest first, then YouTube
            uploads. Released covers with a video come first.
        """
        size = pick_limit(
            limit, self._settings.covers_limit, self._settings.result_limit_max
        )
        words = (title, artist, self._settings.cover_query_word)
        query = " ".join(word for word in words if word)
        with ThreadPoolExecutor(max_workers=2) as pool:
            released_job = pool.submit(
                try_fetch,
                self._musicbrainz.source,
                lambda: self._musicbrainz.find_covers(
                    title,
                    artist,
                    self._settings.covers_max_recordings,
                    self._settings.covers_recording_checks,
                ),
            )
            videos_job = pool.submit(
                try_fetch,
                self._youtube.source,
                lambda: self._youtube.search_videos(
                    query, self._settings.youtube_fetch_size
                ),
            )
        released, videos = released_job.result(), videos_job.result()
        wanted = title.casefold()
        cover_videos = [
            video
            for video in videos.items
            if video.kind == "cover" and wanted in video.title.casefold()
        ]
        covers = _merge_covers(released.items, cover_videos)[:size]
        result = build_result(
            covers, [released, videos], empty_note="No covers found. Try web_search."
        )
        if any(cover.source == self._youtube.source for cover in covers):
            result.warnings.append(
                "YouTube covers are uploads, not releases. Their artist is the "
                "channel name, which may not be the singer."
            )
        if not artist and released.items:
            result.warnings.append(
                "Without the original artist, the covers may be of another song "
                "with the same title."
            )
        return result

    def _pick_live_word(self, text: str) -> str:
        """Pick the word that marks a live search, by the text's script."""
        if re.search(r"[一-鿿]", text):
            return self._settings.live_query_word_han
        return self._settings.live_query_word

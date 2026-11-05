"""Find live performances and cover versions."""

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from src.adapters.secondhandsongs import SecondHandSongsAdapter
from src.adapters.youtube import YouTubeAdapter
from src.config import Settings
from src.core.schema import Cover, ToolResult, Video
from src.services.common import build_result, dedupe_items, pick_limit, try_fetch


def _rank_live(
    video: Video, artist: str, title: str | None
) -> tuple[bool, bool, bool, int]:
    """Sort key: song title match, live, official channel, then the most views."""
    has_title = not title or title.casefold() in video.title.casefold()
    official = video.official_channel or video.channel.casefold() == artist.casefold()
    return (not has_title, video.kind != "live", not official, -(video.views or 0))


def _merge_covers(covers: Sequence[Cover], videos: Sequence[Video]) -> list[Cover]:
    """Add videos to the covers they show, then list the other videos as covers.

    Args:
        covers: The base list.
        videos: Videos of covers.

    Returns:
        The merged covers, with one entry per artist and title.
    """
    unused = list(videos)
    merged: list[Cover] = []
    for cover in covers:
        performer = cover.artist.casefold()
        video = next(
            (v for v in unused if performer in f"{v.title} {v.channel}".casefold()),
            None,
        )
        if video:
            unused.remove(video)
            cover = cover.model_copy(update={"video_url": video.url})
        merged.append(cover)
    merged.extend(
        Cover(
            source=video.source,
            url=video.url,
            fetched_at=video.fetched_at,
            title=video.title,
            artist=video.channel,
            video_url=video.url,
        )
        for video in unused
    )
    return dedupe_items(
        merged, lambda cover: (cover.artist.casefold(), cover.title.casefold())
    )


class PerformanceService:
    """Answers questions about performances of a song."""

    def __init__(
        self,
        youtube: YouTubeAdapter,
        secondhandsongs: SecondHandSongsAdapter,
        settings: Settings,
    ) -> None:
        """Set up the service.

        Args:
            youtube: The video adapter.
            secondhandsongs: The covers adapter.
            settings: The application settings.
        """
        self._youtube = youtube
        self._secondhandsongs = secondhandsongs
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
            year: Only videos published in this year.
            limit: The maximum number of videos.

        Returns:
            The videos: song title matches first, then live videos, then
            official channels, then most viewed.
        """
        size = pick_limit(
            limit, self._settings.live_limit, self._settings.result_limit_max
        )
        query = " ".join(part for part in (artist, title, "live") if part)
        attempt = try_fetch(
            self._youtube.source,
            lambda: self._youtube.search_videos(
                query,
                self._settings.youtube_fetch_size,
                f"{year}-01-01" if year else None,
                f"{year + 1}-01-01" if year else None,
            ),
        )
        videos = [video for video in attempt.items if video.kind != "cover"]
        videos.sort(key=lambda video: _rank_live(video, artist, title))
        return build_result(videos[:size], [attempt])

    def find_covers(
        self,
        title: str,
        artist: str | None = None,
        limit: int | None = None,
    ) -> ToolResult[Cover]:
        """Find covers of a song, from both sources at once.

        Args:
            title: The song title.
            artist: The original artist. Helps matching.
            limit: The maximum number of covers.

        Returns:
            SecondHandSongs covers first, then covers only YouTube has.
        """
        size = pick_limit(
            limit, self._settings.covers_limit, self._settings.result_limit_max
        )
        query = " ".join(part for part in (title, artist, "cover") if part)
        with ThreadPoolExecutor(max_workers=2) as pool:
            covers_job = pool.submit(
                try_fetch,
                self._secondhandsongs.source,
                lambda: self._secondhandsongs.find_covers(title, artist, size),
            )
            videos_job = pool.submit(
                try_fetch,
                self._youtube.source,
                lambda: self._youtube.search_videos(
                    query, self._settings.youtube_fetch_size
                ),
            )
        covers, videos = covers_job.result(), videos_job.result()
        wanted = title.casefold()
        cover_videos = [
            video
            for video in videos.items
            if video.kind == "cover" and wanted in video.title.casefold()
        ]
        return build_result(
            _merge_covers(covers.items, cover_videos)[:size], [covers, videos]
        )

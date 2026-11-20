"""The logic between tools and adapters: merge, dedupe and rank."""

from dataclasses import dataclass

import httpx

from src.adapters import build_adapters
from src.adapters.spotify import SpotifyClient
from src.config import Settings
from src.services.audio import AudioService
from src.services.awards import AwardService
from src.services.catalog import CatalogService
from src.services.charts import ChartService
from src.services.events import EventService
from src.services.images import ImageService, SpotifyImages
from src.services.news import NewsService
from src.services.performances import PerformanceService
from src.services.playback import PlaybackService
from src.services.playlists import PlaylistService
from src.services.webpages import WebpageService


@dataclass(frozen=True)
class Services:
    """Every service the tools can call."""

    catalog: CatalogService
    charts: ChartService
    awards: AwardService
    performances: PerformanceService
    events: EventService
    news: NewsService
    images: ImageService
    audio: AudioService
    playback: PlaybackService
    playlists: PlaylistService
    webpages: WebpageService


def build_services(settings: Settings, user_id: str) -> Services:
    """Build every service and the adapters behind them.

    Args:
        settings: The application settings.
        user_id: Whose Spotify the playback and playlist services use.

    Returns:
        All the services.
    """
    adapters = build_adapters(settings)
    spotify = SpotifyClient(
        settings, user_id, httpx.Client(timeout=settings.http_timeout_s)
    )
    spotify_images = SpotifyImages(spotify)
    return Services(
        catalog=CatalogService(adapters.musicbrainz, settings),
        charts=ChartService(adapters.lastfm, settings),
        awards=AwardService(adapters.wikidata, adapters.musicbrainz),
        performances=PerformanceService(
            adapters.youtube, adapters.musicbrainz, settings
        ),
        events=EventService(adapters.ticketmaster, settings),
        news=NewsService(adapters.brave, adapters.newsapi, settings),
        images=ImageService(
            {
                adapters.brave.source: adapters.brave.search_images,
                "spotify_artist": spotify_images.find_artist_images,
                "spotify_album": spotify_images.find_album_images,
                "spotify_song": spotify_images.find_song_images,
            },
            settings.image_sources,
            settings.image_limit,
            settings.result_limit_max,
        ),
        audio=AudioService(adapters.itunes, settings),
        playback=PlaybackService(spotify, settings.playback_queue_limit),
        playlists=PlaylistService(
            spotify,
            settings.spotify_page_size,
            settings.playlist_songs_max,
            settings.spotify_items_per_call,
            settings.playlist_public,
        ),
        webpages=WebpageService(
            adapters.webpage,
            settings.webpage_text_max_chars,
            settings.fetch_webpage_max_chars,
        ),
    )

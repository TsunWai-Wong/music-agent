"""One adapter per music API. Each returns the common schema."""

from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial

from pydantic import SecretStr

from src.adapters.brave import BraveAdapter
from src.adapters.itunes import ItunesAdapter
from src.adapters.lastfm import LastfmAdapter
from src.adapters.musicbrainz import MusicBrainzAdapter
from src.adapters.newsapi import NewsApiAdapter
from src.adapters.ticketmaster import TicketmasterAdapter
from src.adapters.webpage import WebpageAdapter, check_public_host
from src.adapters.wiki_commons import WikiCommonsAdapter
from src.adapters.wikidata import WikidataAdapter
from src.adapters.youtube import YouTubeAdapter
from src.config import Settings
from src.core.cache import DiskCache
from src.core.http import HttpClient
from src.core.rate_limit import RateLimiter


@dataclass(frozen=True)
class Adapters:
    """Every adapter the services can call."""

    musicbrainz: MusicBrainzAdapter
    wikidata: WikidataAdapter
    wiki_commons: WikiCommonsAdapter
    lastfm: LastfmAdapter
    youtube: YouTubeAdapter
    ticketmaster: TicketmasterAdapter
    brave: BraveAdapter
    newsapi: NewsApiAdapter
    itunes: ItunesAdapter
    webpage: WebpageAdapter


def _build_client(
    settings: Settings,
    cache: DiskCache,
    source: str,
    base_url: str,
    headers: Mapping[str, str] | None = None,
    auth_params: Mapping[str, str] | None = None,
    blocked_reason: str | None = None,
    error_field: str | None = None,
) -> HttpClient:
    """Build one API's client, reading its TTL and rate limit by name.

    Args:
        settings: The application settings.
        cache: The shared disk cache.
        source: The API's name. Must match its cache_ttl and rate_interval keys.
        base_url: The start of every request URL.
        headers: Headers for every request.
        auth_params: Secret query values.
        blocked_reason: Why the API can't be used, if so.
        error_field: A body field that marks an error sent with HTTP 200.

    Returns:
        The client.
    """
    return HttpClient(
        source=source,
        base_url=base_url,
        timeout_s=settings.http_timeout_s,
        retries=settings.http_retries,
        backoff_s=settings.http_backoff_s,
        max_retry_wait_s=settings.http_max_retry_wait_s,
        limiter=RateLimiter(getattr(settings, f"rate_interval_{source}_s")),
        cache=cache,
        ttl_s=getattr(settings, f"cache_ttl_{source}_s"),
        headers=headers,
        auth_params=auth_params,
        blocked_reason=blocked_reason,
        error_field=error_field,
    )


def _read_secret(secret: SecretStr | None) -> str:
    """Return a secret's value, or an empty string if it is not set."""
    return secret.get_secret_value() if secret else ""


def _explain_missing(key: str, env_name: str) -> str | None:
    """Return the reason an API is blocked when its key is missing."""
    return None if key else f"{env_name} is not set"


def build_adapters(settings: Settings) -> Adapters:
    """Build every adapter from the settings.

    A missing API key doesn't fail here. That adapter's calls raise
    ProviderError, so the other adapters keep working.

    Args:
        settings: The application settings.

    Returns:
        All the adapters.
    """
    cache = DiskCache(settings.cache_dir)
    app_agent = {"User-Agent": settings.app_user_agent}
    lastfm_key = _read_secret(settings.lastfm_api_key)
    youtube_key = _read_secret(settings.youtube_api_key)
    ticketmaster_key = _read_secret(settings.ticketmaster_api_key)
    brave_key = _read_secret(settings.brave_search_api_key)
    newsapi_key = _read_secret(settings.newsapi_key)

    return Adapters(
        musicbrainz=MusicBrainzAdapter(
            _build_client(
                settings,
                cache,
                "musicbrainz",
                settings.musicbrainz_base_url,
                headers={**app_agent, "Accept": "application/json"},
            ),
            web_url=settings.musicbrainz_web_url,
            page_size=settings.musicbrainz_page_size,
        ),
        wikidata=WikidataAdapter(
            _build_client(
                settings,
                cache,
                "wikidata",
                settings.wikidata_sparql_url,
                headers={**app_agent, "Accept": "application/sparql-results+json"},
            ),
            language=settings.wikidata_language,
        ),
        wiki_commons=WikiCommonsAdapter(
            _build_client(
                settings,
                cache,
                "wiki_commons",
                settings.wiki_commons_api_url,
                headers=app_agent,
                error_field="error",
            ),
            thumb_width=settings.wiki_commons_thumb_width,
        ),
        lastfm=LastfmAdapter(
            _build_client(
                settings,
                cache,
                "lastfm",
                settings.lastfm_base_url,
                auth_params={"api_key": lastfm_key},
                blocked_reason=_explain_missing(lastfm_key, "LASTFM_API_KEY"),
                error_field="error",
            )
        ),
        youtube=YouTubeAdapter(
            _build_client(
                settings,
                cache,
                "youtube",
                settings.youtube_base_url,
                headers={"X-Goog-Api-Key": youtube_key},
                blocked_reason=_explain_missing(youtube_key, "YOUTUBE_API_KEY"),
            ),
            watch_url=settings.youtube_watch_url,
            live_keywords=settings.youtube_live_keywords,
            cover_keywords=settings.youtube_cover_keywords,
            official_keywords=settings.youtube_official_keywords,
            other_keywords=settings.youtube_other_keywords,
        ),
        ticketmaster=TicketmasterAdapter(
            _build_client(
                settings,
                cache,
                "ticketmaster",
                settings.ticketmaster_base_url,
                auth_params={"apikey": ticketmaster_key},
                blocked_reason=_explain_missing(
                    ticketmaster_key, "TICKETMASTER_API_KEY"
                ),
            ),
            page_size=settings.ticketmaster_page_size,
        ),
        brave=BraveAdapter(
            _build_client(
                settings,
                cache,
                "brave",
                settings.brave_base_url,
                headers={
                    "Accept": "application/json",
                    "X-Subscription-Token": brave_key,
                },
                blocked_reason=_explain_missing(brave_key, "BRAVE_SEARCH_API_KEY"),
            )
        ),
        newsapi=NewsApiAdapter(
            _build_client(
                settings,
                cache,
                "newsapi",
                settings.newsapi_base_url,
                headers={"X-Api-Key": newsapi_key},
                blocked_reason=_explain_missing(newsapi_key, "NEWSAPI_KEY"),
            )
        ),
        itunes=ItunesAdapter(
            _build_client(
                settings, cache, "itunes", settings.itunes_base_url, headers=app_agent
            ),
            country=settings.itunes_country,
        ),
        webpage=WebpageAdapter(
            HttpClient(
                source="web",
                base_url="",
                timeout_s=settings.http_timeout_s,
                retries=settings.http_retries,
                backoff_s=settings.http_backoff_s,
                max_retry_wait_s=settings.http_max_retry_wait_s,
                limiter=RateLimiter(settings.rate_interval_web_s),
                cache=cache,
                # Never cached: a page check needs a fresh copy.
                ttl_s=0,
                headers={"User-Agent": settings.webpage_user_agent},
                check_request=partial(check_public_host, "web"),
            )
        ),
    )

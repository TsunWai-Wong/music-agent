"""The logic between tools and adapters: merge, dedupe and rank."""

from dataclasses import dataclass

from src.adapters import build_adapters
from src.config import Settings
from src.services.awards import AwardService
from src.services.catalog import CatalogService
from src.services.charts import ChartService
from src.services.events import EventService
from src.services.news import NewsService
from src.services.performances import PerformanceService


@dataclass(frozen=True)
class Services:
    """Every service the tools can call."""

    catalog: CatalogService
    charts: ChartService
    awards: AwardService
    performances: PerformanceService
    events: EventService
    news: NewsService


def build_services(settings: Settings) -> Services:
    """Build every service and the adapters behind them.

    Args:
        settings: The application settings.

    Returns:
        All the services.
    """
    adapters = build_adapters(settings)
    return Services(
        catalog=CatalogService(adapters.musicbrainz, settings),
        charts=ChartService(adapters.lastfm, settings),
        awards=AwardService(adapters.wikidata, adapters.musicbrainz),
        performances=PerformanceService(
            adapters.youtube, adapters.secondhandsongs, settings
        ),
        events=EventService(adapters.ticketmaster, settings),
        news=NewsService(adapters.brave, adapters.newsapi, settings),
    )

"""The music tools the agent sees. Each one returns a ToolResult as JSON."""

from agent.subagents import SubAgentRegistry
from agent.tool_registry import ToolRegistry
from src.services import Services
from src.tools.appreciation_subagent import build_appreciation_subagent_tools
from src.tools.audio import build_audio_tools
from src.tools.charts_awards import build_chart_award_tools
from src.tools.concerts import build_concert_tools
from src.tools.images import build_image_tools
from src.tools.music_info import build_music_info_tools
from src.tools.news_web import build_news_web_tools
from src.tools.performances import build_performance_tools
from src.tools.spotify_playback import build_playback_tools
from src.tools.spotify_playlists import build_playlist_tools
from src.tools.webpages import build_webpage_tools


def register_all(registry: ToolRegistry, services: Services) -> None:
    """Add every music tool to a registry.

    Args:
        registry: The registry the agent reads.
        services: The services behind the tools.
    """
    read_only_tools = [
        *build_music_info_tools(services.catalog),
        *build_chart_award_tools(services.charts, services.awards),
        *build_performance_tools(services.performances),
        *build_concert_tools(services.events),
        *build_news_web_tools(services.news),
        *build_image_tools(services.images),
        *build_audio_tools(services.audio),
        *build_webpage_tools(services.webpages),
    ]
    for tool in read_only_tools:
        # The HTTP client and cache are safe across threads. Each audio
        # analysis uses its own temp folder.
        registry.register_tool(tool.__name__, tool, parallel_safe=True)
    spotify_tools = [
        *build_playback_tools(services.playback),
        *build_playlist_tools(services.playlists),
    ]
    for tool in spotify_tools:
        # They change the user's Spotify, so calls must run in order.
        registry.register_tool(tool.__name__, tool, parallel_safe=False)


def register_appreciation_tools(registry: ToolRegistry, services: Services) -> None:
    """Add the read-only research tools the appreciation sub-agent uses.

    Args:
        registry: The registry the sub-agent reads.
        services: The services behind the tools.
    """
    tools = [
        *build_news_web_tools(services.news),
        *build_webpage_tools(services.webpages),
        *build_music_info_tools(services.catalog),
        *build_performance_tools(services.performances),
        *build_audio_tools(services.audio),
    ]
    for tool in tools:
        registry.register_tool(tool.__name__, tool, parallel_safe=True)


def register_subagent_tools(
    registry: ToolRegistry, subagents: SubAgentRegistry, appreciation_agent_name: str
) -> None:
    """Add the tools that start sub-agents.

    Args:
        registry: The registry the main agent reads.
        subagents: The registry that holds the sub-agents.
        appreciation_agent_name: The appreciation sub-agent's name.
    """
    tools = build_appreciation_subagent_tools(subagents, appreciation_agent_name)
    for tool in tools:
        # Each call runs in its own child run with its own tools.
        registry.register_tool(
            tool.__name__, tool, wants_state=True, parallel_safe=True
        )

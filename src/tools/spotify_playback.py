"""A tool that reads and controls the user's Spotify player."""

from collections.abc import Callable

from src.services.playback import PlaybackService


def build_playback_tools(playback: PlaybackService) -> list[Callable[..., str]]:
    """Build the playback tools.

    Args:
        playback: The service behind the tools.

    Returns:
        The tools.
    """

    def control_playback(action: str, song: str | None = None) -> str:
        """See or control what plays on the user's active Spotify device.

        Args:
            action: status, play, pause, next, previous or queue. status says
                what is playing and what comes next. play with no song resumes.
            song: Song and artist to play or queue, such as "Hello Adele".
                Only for play and queue.
        """
        return playback.run_action(action, song).model_dump_json()

    return [control_playback]

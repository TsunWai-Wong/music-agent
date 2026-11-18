"""A tool that reads the user's Spotify playlists."""

from collections.abc import Callable

from src.services.playlists import PlaylistService


def build_playlist_tools(playlists: PlaylistService) -> list[Callable[..., str]]:
    """Build the playlist tools.

    Args:
        playlists: The service behind the tools.

    Returns:
        The tools.
    """

    def manage_playlist(action: str, playlist: str | None = None) -> str:
        """Read the user's Spotify playlists.

        Args:
            action: list or show. list gives the user's playlists. show gives
                the songs in one playlist.
            playlist: The playlist name, such as "Gym". Only for show.
        """
        return playlists.run_action(action, playlist).model_dump_json()

    return [manage_playlist]

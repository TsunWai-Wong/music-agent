"""A tool that reads and changes the user's Spotify playlists."""

from collections.abc import Callable

from pydantic import validate_call

from src.services.playlists import PlaylistService, SongRef


def build_playlist_tools(playlists: PlaylistService) -> list[Callable[..., str]]:
    """Build the playlist tools.

    Args:
        playlists: The service behind the tools.

    Returns:
        The tools.
    """

    # Turns the model's song dicts into SongRef, and rejects bad fields.
    @validate_call
    def manage_playlist(
        action: str,
        playlist: str | None = None,
        songs: list[SongRef] | None = None,
        description: str | None = None,
    ) -> str:
        """Read or change the user's Spotify playlists.

        Args:
            action: list, show, create, add or remove. list gives the user's
                playlists. show gives the songs in one playlist. create makes
                a playlist. add and remove change a playlist the user owns.
            playlist: The playlist name, such as "Gym". For every action but
                list.
            songs: For create, add and remove. Give each song's title and
                artist, or its url from an earlier result. For remove, the
                title alone also works.
            description: The new playlist's description. Only for create.
        """
        return playlists.run_action(
            action, playlist, songs, description
        ).model_dump_json()

    return [manage_playlist]

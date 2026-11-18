"""A tool that measures what a song sounds like."""

from collections.abc import Callable

from src.services.audio import AudioService


def build_audio_tools(audio: AudioService) -> list[Callable[..., str]]:
    """Build the audio tools.

    Args:
        audio: The service behind the tools.

    Returns:
        The tools.
    """

    def analyze_audio(title: str, artist: str) -> str:
        """Measure a song's tempo, key, loudness and tone from its iTunes
        preview. Tempo and key are estimates.

        Args:
            title: Song title.
            artist: Artist name.
        """
        return audio.analyze_audio(title, artist).model_dump_json()

    return [analyze_audio]

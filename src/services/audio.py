"""Measure what a song sounds like from its iTunes preview."""

import shutil
import subprocess
import tempfile
from pathlib import Path

import librosa

from src.adapters.itunes import ItunesAdapter
from src.config import Settings
from src.core.errors import ProviderError
from src.core.schema import AudioAnalysis, ItunesTrack, ToolResult
from src.services.audio_features import Samples, extract_features


class AudioService:
    """Analyses songs' previews."""

    def __init__(self, itunes: ItunesAdapter, settings: Settings) -> None:
        """Set up the service.

        Args:
            itunes: Finds songs and downloads their previews.
            settings: The application settings.
        """
        self._itunes = itunes
        self._settings = settings

    def analyze_audio(self, title: str, artist: str) -> ToolResult[AudioAnalysis]:
        """Measure a song's tempo, key, loudness and tone from its preview.

        Uses the first iTunes match that has a preview.

        Args:
            title: The song's title.
            artist: The song's artist.

        Returns:
            One analysis, or an error that says why there is none.
        """
        ffmpeg = shutil.which(self._settings.ffmpeg_path)
        if ffmpeg is None:
            return ToolResult(error="ffmpeg was not found. Set FFMPEG_PATH in .env.")

        try:
            tracks = self._itunes.search_songs(
                f"{title} {artist}", self._settings.itunes_search_limit
            )
        except ProviderError as exc:
            return ToolResult(error=str(exc))
        if not tracks:
            return ToolResult(error=f"No iTunes song matches {title} by {artist}.")
        picked = _pick_preview(tracks)
        if picked is None:
            return ToolResult(
                error=f"No iTunes match for {title} by {artist} has a preview."
            )
        track, preview_url = picked

        try:
            samples = self._load_preview(preview_url, ffmpeg)
        except ProviderError as exc:
            return ToolResult(error=str(exc))
        except subprocess.CalledProcessError:
            return ToolResult(error="ffmpeg could not decode the preview.")

        return ToolResult(
            items=[self._build_analysis(track, samples)],
            sources_used=[track.source],
            warnings=[
                "Tempo and key are estimates from a short preview. The tempo "
                "may be half or double the real one."
            ],
        )

    def _load_preview(self, url: str, ffmpeg: str) -> Samples:
        """Download a preview and decode it to mono samples.

        The files are deleted afterwards, even after an error.

        Args:
            url: The preview's URL.
            ffmpeg: The path to ffmpeg.

        Returns:
            The samples at audio_sample_rate, at most audio_max_seconds long.

        Raises:
            ProviderError: The download failed.
            subprocess.CalledProcessError: ffmpeg could not decode the file.
        """
        audio = self._itunes.download_preview(url)
        with tempfile.TemporaryDirectory() as folder:
            # No suffix, so ffmpeg finds the format from the bytes.
            src = Path(folder, "preview")
            dst = Path(folder, "preview.wav")
            src.write_bytes(audio)
            _decode_audio(
                src,
                dst,
                ffmpeg,
                self._settings.audio_sample_rate,
                self._settings.audio_max_seconds,
            )
            samples, _ = librosa.load(dst, sr=None)
        return samples

    def _build_analysis(self, track: ItunesTrack, samples: Samples) -> AudioAnalysis:
        """Extract the features and wrap them with the track.

        Args:
            track: The song the samples come from.
            samples: Mono samples at audio_sample_rate.

        Returns:
            The analysis.
        """
        settings = self._settings
        features = extract_features(
            samples,
            settings.audio_sample_rate,
            settings.audio_low_cutoff_hz,
            settings.audio_mfcc_count,
            settings.audio_key_major_profile,
            settings.audio_key_minor_profile,
            settings.audio_round_digits,
        )
        return AudioAnalysis(
            source=track.source,
            url=track.url,
            fetched_at=track.fetched_at,
            track=track,
            features=features,
            sample_seconds=round(
                len(samples) / settings.audio_sample_rate, settings.audio_round_digits
            ),
            analysis_version=settings.audio_analysis_version,
        )


def _pick_preview(tracks: list[ItunesTrack]) -> tuple[ItunesTrack, str] | None:
    """Find the first song that has a preview.

    Args:
        tracks: The songs, best match first.

    Returns:
        The song and its preview URL, or None if no song has one.
    """
    for track in tracks:
        if track.preview_url:
            return track, track.preview_url
    return None


def _decode_audio(
    src: Path, dst: Path, ffmpeg: str, sample_rate: int, max_seconds: float
) -> None:
    """Decode an audio file to a mono WAV file with ffmpeg.

    Args:
        src: The file to decode, in any format ffmpeg reads.
        dst: The WAV file to write.
        ffmpeg: The path to ffmpeg.
        sample_rate: Samples per second in the WAV file.
        max_seconds: The most audio to keep, from the start.

    Raises:
        subprocess.CalledProcessError: ffmpeg could not decode the file.
    """
    subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-i",
            str(src),
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-t",
            str(max_seconds),
            str(dst),
        ],
        check=True,
        capture_output=True,
    )

"""Tests for AudioService and _decode_audio. No network."""

import datetime as dt
import io
import shutil
import tempfile
import wave
from pathlib import Path
from typing import NoReturn, cast

import librosa
import numpy as np
import pytest

from src.adapters.itunes import ItunesAdapter
from src.config import Settings
from src.core.errors import ProviderError
from src.core.schema import ItunesTrack
from src.services.audio import AudioService, _decode_audio

_FETCHED_AT = dt.datetime(2026, 11, 18, tzinfo=dt.UTC)
# Higher than audio_sample_rate, like a real preview.
_SOURCE_RATE = 44100
_BPM = 120


class _FakeItunes:
    """Stands in for ItunesAdapter. Records calls and returns set replies."""

    def __init__(self, tracks: list[ItunesTrack], audio: bytes = b"") -> None:
        """Set up the fake.

        Args:
            tracks: The songs that search_songs returns.
            audio: The bytes that download_preview returns.
        """
        self.source = "itunes"
        self.tracks = tracks
        self.audio = audio
        self.searches: list[tuple[str, int]] = []
        self.downloads: list[str] = []

    def search_songs(self, term: str, limit: int) -> list[ItunesTrack]:
        """Record the search and return the set songs.

        Args:
            term: The words searched for.
            limit: The maximum number of songs.

        Returns:
            The set songs.
        """
        self.searches.append((term, limit))
        return self.tracks

    def download_preview(self, url: str) -> bytes:
        """Record the download and return the set bytes.

        Args:
            url: The preview's URL.

        Returns:
            The set bytes.
        """
        self.downloads.append(url)
        return self.audio


@pytest.fixture(scope="module")
def settings() -> Settings:
    """Load the settings once for every test here.

    Returns:
        The settings from .env and config.toml.
    """
    return Settings()


@pytest.fixture
def ffmpeg(settings: Settings) -> str:
    """Find ffmpeg, or skip the test when it is not installed.

    Args:
        settings: The settings that hold FFMPEG_PATH.

    Returns:
        The path to ffmpeg.
    """
    path = shutil.which(settings.ffmpeg_path)
    if path is None:
        pytest.skip("ffmpeg is not installed")
    return path


def _make_track(title: str, preview_url: str | None) -> ItunesTrack:
    """Make an iTunes song.

    Args:
        title: The song's title.
        preview_url: The song's preview URL, if it has one.

    Returns:
        The song.
    """
    return ItunesTrack(
        source="itunes",
        url=f"https://music.test/{title}",
        fetched_at=_FETCHED_AT,
        title=title,
        artist="Artist",
        preview_url=preview_url,
    )


def _make_wav(seconds: float, channels: int) -> bytes:
    """Make a WAV file of a click track at _BPM.

    Args:
        seconds: The file's length.
        channels: 1 for mono, 2 for stereo.

    Returns:
        The file's bytes.
    """
    length = int(seconds * _SOURCE_RATE)
    times = np.arange(0, seconds, 60 / _BPM)
    clicks = librosa.clicks(times=times, sr=_SOURCE_RATE, length=length)
    pcm = (np.clip(clicks, -1, 1) * 32767).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as file:
        file.setnchannels(channels)
        file.setsampwidth(2)
        file.setframerate(_SOURCE_RATE)
        file.writeframes(np.column_stack([pcm] * channels).tobytes())
    return buffer.getvalue()


def _make_service(fake: _FakeItunes, settings: Settings) -> AudioService:
    """Return a service that calls the fake.

    Args:
        fake: The fake iTunes adapter.
        settings: The settings to use.

    Returns:
        The service.
    """
    return AudioService(cast(ItunesAdapter, fake), settings)


def _fail(*args: object) -> NoReturn:
    """Fail like an iTunes call that timed out.

    Args:
        *args: The call's arguments, ignored.

    Raises:
        ProviderError: Always.
    """
    raise ProviderError("itunes", "timeout")


def test_decode_makes_short_mono_wav(ffmpeg: str, tmp_path: Path) -> None:
    """A 3 s stereo file becomes 2 s of mono at the asked rate."""
    src = tmp_path / "in"
    dst = tmp_path / "out.wav"
    src.write_bytes(_make_wav(3, channels=2))
    _decode_audio(src, dst, ffmpeg, sample_rate=16000, max_seconds=2)
    with wave.open(str(dst)) as file:
        assert file.getnchannels() == 1
        assert file.getframerate() == 16000
        assert file.getnframes() == 2 * 16000


def test_analyzes_first_song_with_preview(settings: Settings, ffmpeg: str) -> None:
    """The first song with a preview is analysed and returned."""
    tracks = [
        _make_track("No Preview", None),
        _make_track("First", "https://audio.test/first.m4a"),
        _make_track("Second", "https://audio.test/second.m4a"),
    ]
    fake = _FakeItunes(tracks, _make_wav(10, channels=2))
    result = _make_service(fake, settings).analyze_audio("Song", "Artist")

    assert result.error is None
    assert result.sources_used == ["itunes"]
    assert fake.searches == [("Song Artist", settings.itunes_search_limit)]
    assert fake.downloads == ["https://audio.test/first.m4a"]
    [analysis] = result.items
    assert analysis.track == tracks[1]
    assert analysis.url == tracks[1].url
    assert analysis.features.tempo_bpm == pytest.approx(_BPM, abs=1)
    assert analysis.sample_seconds == 10
    assert analysis.analysis_version == settings.audio_analysis_version


def test_cuts_preview_to_max_seconds(settings: Settings, ffmpeg: str) -> None:
    """Only audio_max_seconds of the preview is analysed."""
    short = settings.model_copy(update={"audio_max_seconds": 4.0})
    fake = _FakeItunes(
        [_make_track("Song", "https://audio.test/song.m4a")],
        _make_wav(10, channels=1),
    )
    [analysis] = _make_service(fake, short).analyze_audio("Song", "Artist").items
    assert analysis.sample_seconds == 4


def test_no_match(settings: Settings, ffmpeg: str) -> None:
    """No song gives an error and no download."""
    fake = _FakeItunes([])
    result = _make_service(fake, settings).analyze_audio("Song", "Artist")
    assert result.error == "No iTunes song matches Song by Artist."
    assert fake.downloads == []


def test_no_preview(settings: Settings, ffmpeg: str) -> None:
    """Songs without previews give an error and no download."""
    fake = _FakeItunes([_make_track("Song", None)])
    result = _make_service(fake, settings).analyze_audio("Song", "Artist")
    assert result.error == "No iTunes match for Song by Artist has a preview."
    assert fake.downloads == []


@pytest.mark.parametrize("method", ["search_songs", "download_preview"])
def test_itunes_fails(
    settings: Settings, ffmpeg: str, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    """A failed search or download gives its error."""
    fake = _FakeItunes([_make_track("Song", "https://audio.test/song.m4a")])
    monkeypatch.setattr(fake, method, _fail)
    result = _make_service(fake, settings).analyze_audio("Song", "Artist")
    assert result.error == "itunes failed: timeout"


def test_bad_audio(settings: Settings, ffmpeg: str) -> None:
    """Bytes that are not audio give an error, not a traceback."""
    fake = _FakeItunes(
        [_make_track("Song", "https://audio.test/song.m4a")], b"not audio"
    )
    result = _make_service(fake, settings).analyze_audio("Song", "Artist")
    assert result.error == "ffmpeg could not decode the preview."


def test_missing_ffmpeg(settings: Settings) -> None:
    """A wrong FFMPEG_PATH gives an error before any iTunes call."""
    broken = settings.model_copy(update={"ffmpeg_path": "no-such-ffmpeg"})
    fake = _FakeItunes([_make_track("Song", "https://audio.test/song.m4a")])
    result = _make_service(fake, broken).analyze_audio("Song", "Artist")
    assert result.error == "ffmpeg was not found. Set FFMPEG_PATH in .env."
    assert fake.searches == []


@pytest.mark.parametrize("audio", [_make_wav(4, channels=1), b"not audio"])
def test_deletes_temp_files(
    settings: Settings,
    ffmpeg: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    audio: bytes,
) -> None:
    """The temp files are gone afterwards, whether decoding works or not."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    fake = _FakeItunes([_make_track("Song", "https://audio.test/song.m4a")], audio)
    _make_service(fake, settings).analyze_audio("Song", "Artist")
    assert list(tmp_path.iterdir()) == []

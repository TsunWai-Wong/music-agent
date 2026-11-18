"""Tests for extract_features on generated signals. No audio files."""

import librosa
import numpy as np
import pytest

from src.config import Settings
from src.core.schema import AudioFeatures
from src.services.audio_features import Samples, extract_features

_SAMPLE_RATE = 22050
_SECONDS = 10


@pytest.fixture(scope="module")
def settings() -> Settings:
    """Load the settings once for every test here.

    Returns:
        The settings from .env and config.toml.
    """
    return Settings()


def _extract(samples: Samples, settings: Settings) -> AudioFeatures:
    """Run extract_features with the values from config.toml.

    Args:
        samples: Mono audio samples at _SAMPLE_RATE.
        settings: The settings that hold the feature values.

    Returns:
        The features.
    """
    return extract_features(
        samples,
        _SAMPLE_RATE,
        settings.audio_low_cutoff_hz,
        settings.audio_mfcc_count,
        settings.audio_key_major_profile,
        settings.audio_key_minor_profile,
        settings.audio_round_digits,
    )


def _make_clicks(bpm: float) -> Samples:
    """Make a click track.

    Args:
        bpm: Clicks per minute.

    Returns:
        _SECONDS of clicks at _SAMPLE_RATE.
    """
    times = np.arange(0, _SECONDS, 60 / bpm)
    return librosa.clicks(times=times, sr=_SAMPLE_RATE, length=_SECONDS * _SAMPLE_RATE)


def _make_tones(*frequencies_hz: float) -> Samples:
    """Make sine waves that play together.

    Args:
        *frequencies_hz: The frequency of each sine wave.

    Returns:
        _SECONDS of sound at _SAMPLE_RATE.
    """
    times = np.arange(_SECONDS * _SAMPLE_RATE) / _SAMPLE_RATE
    waves = [np.sin(2 * np.pi * hz * times) for hz in frequencies_hz]
    return (np.sum(waves, axis=0) / len(waves)).astype(np.float32)


def test_tempo_of_click_track(settings: Settings) -> None:
    """A 120 BPM click track gives about 120 BPM, not beat_track's 117.5."""
    features = _extract(_make_clicks(120), settings)
    assert features.tempo_bpm == pytest.approx(120, abs=1)


# librosa warns when it finds no notes high enough to tune with.
@pytest.mark.filterwarnings("ignore:Trying to estimate tuning")
def test_low_sine(settings: Settings) -> None:
    """A 60 Hz sine is all low energy, with a steady loudness."""
    features = _extract(_make_tones(60), settings)
    assert features.low_frequency_energy > 0.95
    assert features.spectral_centroid < settings.audio_low_cutoff_hz
    assert features.rms_mean == pytest.approx(np.sqrt(0.5), abs=0.01)
    assert features.rms_std < 0.05
    assert len(features.mfcc) == settings.audio_mfcc_count


def test_high_sine_has_no_low_energy(settings: Settings) -> None:
    """A 1 kHz sine has almost no energy below the cutoff."""
    features = _extract(_make_tones(1000), settings)
    assert features.low_frequency_energy < 0.05
    assert features.spectral_centroid == pytest.approx(1000, rel=0.1)


def test_key_of_c_major_chord(settings: Settings) -> None:
    """A C major chord of pure sines gives C major."""
    chord = librosa.note_to_hz(["C4", "E4", "G4"])
    features = _extract(_make_tones(*chord), settings)
    assert features.estimated_key is not None
    assert features.estimated_key.tonic == "C"
    assert features.estimated_key.mode == "major"
    assert features.estimated_key.confidence > 0.5


def test_clicks_against_sine(settings: Settings) -> None:
    """Clicks are percussive, a sine is harmonic, and a mix sits between."""
    clicks = _make_clicks(120)
    sine = _make_tones(440) * 0.3
    click_features = _extract(clicks, settings)
    sine_features = _extract(sine, settings)
    mix_features = _extract(clicks + sine, settings)

    assert click_features.percussive_energy > 0.9
    assert sine_features.harmonic_energy > 0.9
    assert (
        click_features.harmonic_energy
        < mix_features.harmonic_energy
        < sine_features.harmonic_energy
    )
    assert mix_features.harmonic_energy + mix_features.percussive_energy == (
        pytest.approx(1, abs=0.01)
    )


@pytest.mark.filterwarnings("ignore:Trying to estimate tuning")
def test_silence(settings: Settings) -> None:
    """Silence gives no tempo, no key and zero shares, not an error."""
    features = _extract(np.zeros(_SECONDS * _SAMPLE_RATE, np.float32), settings)
    assert features.tempo_bpm is None
    assert features.estimated_key is None
    assert features.low_frequency_energy == 0
    assert features.harmonic_energy == features.percussive_energy == 0


def test_rejects_stereo(settings: Settings) -> None:
    """Two channels raise a ValueError."""
    stereo = np.zeros((2, _SAMPLE_RATE), np.float32)
    with pytest.raises(ValueError, match="mono"):
        _extract(stereo, settings)

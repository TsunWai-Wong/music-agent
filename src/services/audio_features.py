"""Turn mono audio samples into features the model can read."""

from collections.abc import Sequence

import librosa
import numpy as np
import numpy.typing as npt

from src.core.schema import AudioFeatures, EstimatedKey

Samples = npt.NDArray[np.floating]


def extract_features(
    samples: Samples,
    sample_rate: int,
    low_cutoff_hz: float,
    mfcc_count: int,
    major_profile: Sequence[float],
    minor_profile: Sequence[float],
    digits: int,
) -> AudioFeatures:
    """Measure a clip's tempo, loudness, tone and key.

    Args:
        samples: Mono audio samples.
        sample_rate: Samples per second.
        low_cutoff_hz: Energy below this counts as low frequency.
        mfcc_count: How many MFCC means to return.
        major_profile: How much each note is used in a major key, from the
            tonic up.
        minor_profile: The same for a minor key.
        digits: Decimal places to round every value to.

    Returns:
        The features.

    Raises:
        ValueError: The samples have more than one channel.
    """
    if samples.ndim != 1:
        raise ValueError("samples must be mono, a 1-D array.")

    tempo = _estimate_tempo(samples, sample_rate)
    rms = librosa.feature.rms(y=samples)
    centroid = librosa.feature.spectral_centroid(y=samples, sr=sample_rate)
    mfcc = librosa.feature.mfcc(y=samples, sr=sample_rate, n_mfcc=mfcc_count)
    low_share = _measure_low_share(samples, sample_rate, low_cutoff_hz)
    harmonic_share, percussive_share = _split_energy(samples)
    key = _estimate_key(samples, sample_rate, major_profile, minor_profile, digits)

    return AudioFeatures(
        tempo_bpm=None if tempo is None else round(tempo, digits),
        rms_mean=round(float(rms.mean()), digits),
        rms_std=round(float(rms.std()), digits),
        low_frequency_energy=round(low_share, digits),
        spectral_centroid=round(float(centroid.mean()), digits),
        mfcc=[round(float(value), digits) for value in mfcc.mean(axis=1)],
        estimated_key=key,
        harmonic_energy=round(harmonic_share, digits),
        percussive_energy=round(percussive_share, digits),
    )


def _estimate_tempo(samples: Samples, sample_rate: int) -> float | None:
    """Estimate the tempo from the average gap between beats.

    `beat_track`'s own tempo moves in steps of about 5 BPM, so a 120 BPM
    click track comes out as 117.5. The average gap avoids that.

    Args:
        samples: Mono audio samples.
        sample_rate: Samples per second.

    Returns:
        The tempo in BPM, or None if there are fewer than two beats.
    """
    _, beat_times = librosa.beat.beat_track(y=samples, sr=sample_rate, units="time")
    if len(beat_times) < 2:
        return None
    return 60.0 / float(np.mean(np.diff(beat_times)))


def _measure_low_share(samples: Samples, sample_rate: int, cutoff_hz: float) -> float:
    """Measure the share of energy below a cutoff frequency.

    Args:
        samples: Mono audio samples.
        sample_rate: Samples per second.
        cutoff_hz: Energy below this counts as low.

    Returns:
        A share from 0 to 1. It is 0 for silence.
    """
    power = np.abs(librosa.stft(samples)) ** 2
    frequencies = librosa.fft_frequencies(sr=sample_rate)
    total = float(power.sum())
    if total == 0:
        return 0.0
    return float(power[frequencies < cutoff_hz].sum()) / total


def _split_energy(samples: Samples) -> tuple[float, float]:
    """Split the energy into harmonic and percussive shares.

    The shares are of harmonic plus percussive energy, so they add up to 1.

    Args:
        samples: Mono audio samples.

    Returns:
        The harmonic share and the percussive share. Both are 0 for silence.
    """
    harmonic, percussive = librosa.effects.hpss(samples)
    harmonic_energy = float(np.sum(harmonic**2))
    percussive_energy = float(np.sum(percussive**2))
    total = harmonic_energy + percussive_energy
    if total == 0:
        return 0.0, 0.0
    return harmonic_energy / total, percussive_energy / total


def _estimate_key(
    samples: Samples,
    sample_rate: int,
    major_profile: Sequence[float],
    minor_profile: Sequence[float],
    digits: int,
) -> EstimatedKey | None:
    """Find the key whose profile best matches the clip's notes.

    Each profile is shifted to all 12 tonics and compared with Pearson
    correlation.

    Args:
        samples: Mono audio samples.
        sample_rate: Samples per second.
        major_profile: How much each note is used in a major key, from the
            tonic up.
        minor_profile: The same for a minor key.
        digits: Decimal places to round the confidence to.

    Returns:
        The best key, or None when the clip has no notes, as in silence.
    """
    chroma = librosa.feature.chroma_cqt(y=samples, sr=sample_rate).mean(axis=1)
    if chroma.std() == 0:
        return None

    scores = [
        (float(np.corrcoef(chroma, np.roll(profile, tonic))[0, 1]), tonic, mode)
        for mode, profile in (("major", major_profile), ("minor", minor_profile))
        for tonic in range(len(chroma))
    ]
    confidence, tonic, mode = max(scores)
    return EstimatedKey(
        tonic=str(librosa.midi_to_note(tonic, octave=False)),
        mode=mode,
        confidence=round(confidence, digits),
    )

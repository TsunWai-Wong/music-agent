"""Tests for extract_facts in the build-music-profile skill script."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest


@pytest.fixture(scope="module")
def script() -> ModuleType:
    """Load the script as a module. It is not part of a package."""
    root = Path(__file__).resolve().parents[2]
    path = root / "skills" / "build-music-profile" / "scripts" / "spotify_facts.py"
    spec = importlib.util.spec_from_file_location("spotify_facts", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_artist(artist_id: str, name: str, genres: list[str]) -> dict[str, Any]:
    """Build a fake Spotify artist."""
    return {"id": artist_id, "name": name, "genres": genres}


def _make_track(
    track_id: str, name: str, artist: str, release_date: str
) -> dict[str, Any]:
    """Build a fake Spotify track."""
    return {
        "id": track_id,
        "name": name,
        "artists": [{"name": artist}],
        "album": {"release_date": release_date},
    }


def _make_top() -> dict[str, Any]:
    """Build fake top lists with two artists and two tracks."""
    radiohead = _make_artist("a1", "Radiohead", ["art rock", "alternative rock"])
    mitski = _make_artist("a2", "Mitski", ["indie rock", "art rock"])
    return {
        "artists": {"long_term": [radiohead], "short_term": [mitski, radiohead]},
        "tracks": {
            "long_term": [_make_track("t1", "Karma Police", "Radiohead", "1997-05-21")],
            "short_term": [
                _make_track("t2", "Washing Machine Heart", "Mitski", "2018-08-17")
            ],
        },
    }


def test_extract_facts_follows_the_table(script: ModuleType) -> None:
    """Fixed input gives the expected facts, in order."""
    facts = script.extract_facts(
        _make_top(), artists=5, tracks=5, genres=2, decades=1, rising=5
    )

    assert [(f["content"], f["memory_type"]) for f in facts] == [
        ("Long-time favourite artist: Radiohead.", "profile"),
        ('Long-time favourite song: "Karma Police" by Radiohead.', "profile"),
        ("Often listens to: art rock.", "profile"),
        ("Often listens to: alternative rock.", "profile"),
        ("Often listens to music from the 1990s.", "profile"),
        ("Lately into: Mitski.", "current"),
        ('Lately playing a lot: "Washing Machine Heart" by Mitski.', "current"),
    ]
    assert all(f["confidence"] == 2 for f in facts)


def test_extract_facts_is_stable(script: ModuleType) -> None:
    """The same input gives the same facts twice."""
    first = script.extract_facts(_make_top(), 5, 5, 5, 5, 5)
    second = script.extract_facts(_make_top(), 5, 5, 5, 5, 5)

    assert first == second


def test_artist_without_genres(script: ModuleType) -> None:
    """An artist with no genres adds no genre facts and breaks nothing."""
    top = _make_top()
    top["artists"] = {
        "long_term": [{"id": "a1", "name": "Radiohead"}],
        "short_term": [],
    }

    facts = script.extract_facts(top, 5, 5, 5, 5, 5)

    assert not any(f["content"].startswith("Often listens to:") for f in facts)


def test_bad_release_date_is_skipped(script: ModuleType) -> None:
    """A track with no real year adds no decade fact."""
    top = _make_top()
    top["tracks"]["long_term"][0]["album"]["release_date"] = "0000"

    facts = script.extract_facts(top, 5, 5, 5, 5, 5)
    decades = [f["content"] for f in facts if "music from the" in f["content"]]

    assert decades == ["Often listens to music from the 2010s."]


def test_limits_cap_each_group(script: ModuleType) -> None:
    """Zero limits give no facts."""
    assert script.extract_facts(_make_top(), 0, 0, 0, 0, 0) == []

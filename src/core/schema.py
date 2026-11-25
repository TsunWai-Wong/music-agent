"""The common schema every adapter returns."""

import datetime as dt
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, SerializeAsAny

JsonObject = dict[str, Any]


class Ids(BaseModel):
    """IDs of one music entity across services."""

    mbid: str | None = None
    discogs: str | None = None
    spotify: str | None = None
    youtube: str | None = None


class Item(BaseModel):
    """Fields every returned item carries."""

    source: str
    url: str
    fetched_at: dt.datetime


class ToolResult[T: Item](BaseModel):
    """What a tool returns to the model."""

    # SerializeAsAny keeps each subclass's fields in the JSON.
    items: list[SerializeAsAny[T]] = Field(default_factory=list)
    sources_used: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None


class MusicMatch(Item):
    """An artist, recording or release found by search."""

    ids: Ids
    type: str
    name: str
    artist: str | None = None
    year: int | None = None
    match_score: int


class Credit(Item):
    """One person's role on a recording."""

    person: str
    role: str
    instrument: str | None = None


class ChartEntry(Item):
    """One row of a chart."""

    chart: str
    rank: int
    name: str
    artist: str | None = None
    listeners: int | None = None
    playcount: int | None = None
    as_of: dt.date


class Award(Item):
    """An award won or a nomination."""

    subject: str | None = None
    award: str
    year: int | None = None
    result: str
    work: str | None = None


class Video(Item):
    """A video of a performance."""

    title: str
    channel: str
    published: dt.date
    views: int | None = None
    duration_s: int | None = None
    kind: str
    official_channel: bool = False


class Cover(Item):
    """A cover version of a song."""

    title: str
    artist: str
    year: int | None = None
    video_url: str | None = None


class Event(Item):
    """A concert."""

    name: str
    artist: str
    venue: str
    city: str
    country: str
    date: dt.date
    ticket_status: str | None = None


class Article(Item):
    """A news article."""

    title: str
    outlet: str
    published: dt.datetime
    snippet: str | None = None


class WebResult(Item):
    """A web search result."""

    title: str
    snippet: str
    published: dt.date | None = None


class Image(Item):
    """An image, its caption and the page it is on."""

    # The page the image is on.
    url: str
    image_url: str
    thumbnail_url: str | None = None
    caption: str
    # catalog: an official image of the subject. web: a search hit.
    match: Literal["catalog", "web"]


class Webpage(Item):
    """The visible text of a web page. `url` is the page."""

    text: str


class ItunesTrack(Item):
    """A song in the iTunes Store. `url` is its store page."""

    title: str
    artist: str
    album: str | None = None
    genre: str | None = None
    duration_s: int | None = None
    release_date: dt.date | None = None
    artwork_url: str | None = None
    # Some songs have no 30-second preview.
    preview_url: str | None = None


class ItunesAlbum(Item):
    """An album in the iTunes Store. `url` is its store page."""

    title: str
    artist: str
    artwork_url: str | None = None


class EstimatedKey(BaseModel):
    """A clip's likely key, from the Krumhansl-Schmuckler method."""

    tonic: str
    mode: Literal["major", "minor"]
    # How well the clip's notes match the key's profile, from -1 to 1.
    confidence: float


class AudioFeatures(BaseModel):
    """What an audio clip sounds like, in short rounded numbers.

    The three energy fields are shares of the clip's energy, from 0 to 1.
    """

    # None when the clip has fewer than two beats.
    tempo_bpm: float | None
    rms_mean: float
    rms_std: float
    low_frequency_energy: float
    spectral_centroid: float
    mfcc: list[float]
    # None when the clip has no notes, as in silence.
    estimated_key: EstimatedKey | None
    harmonic_energy: float
    percussive_energy: float


class AudioAnalysis(Item):
    """The features of a song's preview. `url` is the song's store page."""

    track: ItunesTrack
    features: AudioFeatures
    # Seconds of audio that were analysed.
    sample_seconds: float
    analysis_version: str


class PlayerItem(BaseModel):
    """A song, podcast episode or ad in the Spotify player."""

    kind: str
    name: str | None = None
    artist: str | None = None
    url: str | None = None


class Playback(Item):
    """What the Spotify player is doing, or what an action did.

    The song fields are empty when there is no song, as after a pause.
    """

    action: str
    kind: str | None = None
    name: str | None = None
    artist: str | None = None
    # An ad or a local file has no Spotify link.
    url: str | None = None  # type: ignore[assignment]
    device: str | None = None
    is_playing: bool | None = None
    queue: list[PlayerItem] = Field(default_factory=list)


PlaylistAction = Literal["listed", "shown", "created", "added", "removed"]


class Playlist(Item):
    """A playlist in the user's Spotify library.

    `action` says what the tool did. `songs` holds the songs it showed, added
    or removed, as `action` says. It is empty for list.
    """

    action: PlaylistAction
    name: str
    owner: str
    # Spotify may leave it out for a playlist the user only follows.
    song_count: int | None = None
    songs: list[PlayerItem] = Field(default_factory=list)


def parse_datetime(text: str | None) -> dt.datetime | None:
    """Read an ISO date or time as an aware datetime, so all sort together.

    Args:
        text: The text to read.

    Returns:
        The value in UTC, or None if it is empty or invalid.
    """
    try:
        value = dt.datetime.fromisoformat(text or "")
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC)


def parse_year(text: str | None) -> int | None:
    """Read the year from a date such as 1984, 1984-12 or 1984-12-01.

    Args:
        text: The text to read.

    Returns:
        The year, or None if there is none.
    """
    match = re.match(r"\d{4}", text or "")
    return int(match.group()) if match else None


def parse_int(value: str | int | None) -> int | None:
    """Read a count that an API may send as text.

    Args:
        value: The value to read.

    Returns:
        The number, or None if it is missing or invalid.
    """
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None

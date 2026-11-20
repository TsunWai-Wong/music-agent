"""Find images of artists, albums, songs and events."""

from collections.abc import Callable, Mapping, Sequence
from functools import partial

from src.config import ImageKind
from src.core.schema import Image, ToolResult
from src.services.common import (
    Attempt,
    build_result,
    dedupe_items,
    pick_limit,
    try_fetch,
)

ImageFinder = Callable[[str, int], Sequence[Image]]


class ImageService:
    """Finds images, trying each kind's sources in order."""

    def __init__(
        self,
        finders: Mapping[str, ImageFinder],
        sources: Mapping[ImageKind, Sequence[str]],
        default_limit: int,
        max_limit: int,
    ) -> None:
        """Set up the service.

        Args:
            finders: Each source's image search, by source name. A finder
                takes the query and the limit.
            sources: The source names to try for each kind, in order.
            default_limit: The number of images when none is asked for.
            max_limit: The most images one call returns.

        Raises:
            ValueError: A kind names a source that has no finder.
        """
        unknown = {name for names in sources.values() for name in names}
        unknown -= finders.keys()
        if unknown:
            raise ValueError(f"No image finder for: {', '.join(sorted(unknown))}")
        self._finders = finders
        self._sources = sources
        self._default_limit = default_limit
        self._max_limit = max_limit

    def search_images(
        self, query: str, kind: ImageKind, limit: int | None = None
    ) -> ToolResult[Image]:
        """Search the kind's sources in order, until one finds images.

        Args:
            query: What the image shows, such as an artist and an event.
            kind: One of the kinds in `sources`. The model may send any text,
                so it is checked.
            limit: The maximum number of images.

        Returns:
            The images from the first source that finds any, without repeated
            image links. Sources that failed before it become warnings.
        """
        if kind not in self._sources:
            kinds = ", ".join(self._sources)
            return ToolResult(error=f"Unknown kind {kind!r}. Use one of {kinds}.")
        size = pick_limit(limit, self._default_limit, self._max_limit)
        attempts: list[Attempt[Image]] = []
        for name in self._sources[kind]:
            attempts.append(try_fetch(name, partial(self._finders[name], query, size)))
            if attempts[-1].items:
                break
        unique = dedupe_items(attempts[-1].items, lambda image: image.image_url)
        return build_result(
            unique[:size],
            attempts,
            empty_note="No images found. Try a shorter query or another kind.",
        )

"""Tools that find images."""

from collections.abc import Callable

from src.config import ImageKind
from src.services.images import ImageService


def build_image_tools(images: ImageService) -> list[Callable[..., str]]:
    """Build the image tools.

    Args:
        images: The service behind the tools.

    Returns:
        The tools.
    """

    def search_image(query: str, kind: ImageKind, limit: int | None = None) -> str:
        """Find images with their captions and the pages they are on.

        Args:
            query: What the image shows, such as an artist and an event.
            kind: One of artist, album, song, event, other. event covers
                concerts and award shows. other is for anything else.
            limit: Maximum number of images.

        Returns:
            The images as ToolResult JSON.
        """
        return images.search_images(query, kind, limit).model_dump_json()

    return [search_image]

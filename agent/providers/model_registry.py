"""Map provider names to adapter classes."""

import logging

from .base import Provider
from .gemini_provider import GeminiProvider
from .openai_provider import OpenAIProvider

logger = logging.getLogger(__name__)


class ModelProviderRegistry:
    """Maps a provider name to its adapter class."""

    def __init__(self) -> None:
        """Start with no providers."""
        self.providers: dict[str, type[Provider]] = {}

    def register_provider(self, name: str, provider: type[Provider]) -> None:
        """Add an adapter class under a name."""
        self.providers[name] = provider

    def get_provider(self, name: str) -> type[Provider]:
        """Look up an adapter class.

        Raises:
            KeyError: The name is unknown. The message lists known names.
        """
        try:
            return self.providers[name]
        except KeyError:
            raise KeyError(
                f"Unknown model provider {name!r}. "
                f"Registered providers: {self.list_names()}"
            ) from None

    def list_names(self) -> list[str]:
        """Return the known provider names."""
        return sorted(self.providers)


def build_registry() -> ModelProviderRegistry:
    """Build a registry of every known provider. Add new providers here."""
    registry = ModelProviderRegistry()
    registry.register_provider("openai", OpenAIProvider)
    registry.register_provider("gemini", GeminiProvider)
    return registry

"""Tests for the request the OpenAI provider sends."""

from types import SimpleNamespace
from typing import cast

import pytest
from openai import OpenAI

from agent.providers import Message
from agent.providers.openai_provider import OpenAIProvider
from src.config import Settings


class _FakeCompletions:
    """Keep each request and reply with fixed text."""

    def __init__(self) -> None:
        """Start with no requests."""
        self.requests: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> SimpleNamespace:
        """Record the request, then reply.

        Args:
            **kwargs: The request.

        Returns:
            A reply shaped like a ChatCompletion.
        """
        self.requests.append(kwargs)
        message = SimpleNamespace(content="done", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)


@pytest.mark.parametrize("effort", ["none", None])
def test_reasoning_effort_is_sent_only_when_set(effort: str | None) -> None:
    """The setting reaches the request, and is left out when unset.

    Args:
        effort: The configured reasoning effort.
    """
    settings = Settings().model_copy(update={"openai_reasoning_effort": effort})
    provider = OpenAIProvider(settings, timeout=None)
    completions = _FakeCompletions()
    provider.client = cast(
        OpenAI, SimpleNamespace(chat=SimpleNamespace(completions=completions))
    )

    provider.send_chat([Message(role="user", text="hi")])

    [request] = completions.requests
    assert ("reasoning_effort" in request) is (effort is not None)
    assert request.get("reasoning_effort") == effort

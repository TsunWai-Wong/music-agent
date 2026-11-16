"""Send traces to Phoenix and add helpers for spans."""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from typing import TYPE_CHECKING

import httpx
from openinference.instrumentation import Message as SpanMessage
from openinference.instrumentation import (
    OITracer,
    TokenCount,
    TraceConfig,
    get_llm_attributes,
)
from openinference.instrumentation import ToolCall as SpanToolCall
from opentelemetry import trace

if TYPE_CHECKING:
    from openinference.instrumentation._spans import OpenInferenceSpan

    from src.config import Settings

    from ..providers import ChatResponse, Message, ToolCall

logger = logging.getLogger(__name__)


def setup_tracing(settings: Settings) -> None:
    """Send traces to Phoenix.

    Call once at startup. If Phoenix is down, tracing stays off with a warning.

    Args:
        settings: Application settings.
    """
    endpoint = settings.phoenix_collector_endpoint
    try:
        httpx.get(endpoint, timeout=settings.tracing_probe_timeout_s)
    except httpx.HTTPError as error:
        logger.warning(
            "Tracing is off: Phoenix is not reachable at %s (%s)", endpoint, error
        )
        return
    os.environ.setdefault("PHOENIX_COLLECTOR_ENDPOINT", endpoint)

    from phoenix.otel import register

    project_name = settings.tracing_project_name
    # Batch export, so a stopped Phoenix never blocks the agent.
    # No auto-instrumentation: llm.chat spans already record every provider.
    register(
        project_name=project_name,
        batch=True,
        protocol="http/protobuf",
        verbose=False,
    )
    logger.info("Tracing enabled: project '%s' -> %s", project_name, endpoint)


def get_tracer(name: str) -> OITracer:
    """Return a tracer that understands OpenInference span kinds.

    Safe at import time: it resolves to Phoenix once setup_tracing() runs.

    Args:
        name: The tracer's name.

    Returns:
        The tracer.
    """
    return OITracer(trace.get_tracer(name), config=TraceConfig())


def set_chat_input(
    span: OpenInferenceSpan, messages: Sequence[Message], system: str | None
) -> None:
    """Record the system text and messages sent to a model.

    Args:
        span: The LLM span to write to.
        messages: The conversation.
        system: The system instruction.
    """
    inputs = [SpanMessage(role="system", content=system)] if system else []
    inputs += [_convert_message(message) for message in messages]
    span.set_attributes(get_llm_attributes(input_messages=inputs))


def set_chat_output(span: OpenInferenceSpan, response: ChatResponse) -> None:
    """Record a model's reply and its token counts.

    Args:
        span: The LLM span to write to.
        response: The model's response.
    """
    reply = SpanMessage(
        role="assistant",
        content=response.text or "",
        tool_calls=_convert_tool_calls(response.tool_calls),
    )
    usage = response.usage
    tokens = (
        TokenCount(
            prompt=usage.input_tokens,
            completion=usage.output_tokens,
            total=usage.total_tokens,
        )
        if usage
        else None
    )
    span.set_attributes(get_llm_attributes(output_messages=[reply], token_count=tokens))


def _convert_message(message: Message) -> SpanMessage:
    """Return a message in span form. Attachments are left out."""
    converted = SpanMessage(
        role=message.role,
        content=message.text,
        tool_calls=_convert_tool_calls(message.tool_calls),
    )
    if message.tool_result:
        converted["tool_call_id"] = message.tool_result.call_id
    return converted


def _convert_tool_calls(calls: Sequence[ToolCall]) -> list[SpanToolCall]:
    """Return tool calls in span form. Thought signatures are left out."""
    return [
        SpanToolCall(
            id=call.id, function={"name": call.name, "arguments": call.arguments}
        )
        for call in calls
    ]

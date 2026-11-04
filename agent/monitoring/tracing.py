"""Send traces to Phoenix and add helpers for spans."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from openinference.instrumentation import OITracer, TraceConfig
from openinference.semconv.trace import DocumentAttributes, SpanAttributes
from opentelemetry import trace

if TYPE_CHECKING:
    from openinference.instrumentation._spans import OpenInferenceSpan
    from src.config import Settings

logger = logging.getLogger(__name__)

# No lyrics: they would make every trace megabytes wide.
DOCUMENT_FIELDS = ("title", "artist", "year")


def setup_tracing(settings: Settings) -> None:
    """Send traces to Phoenix and auto-instrument model calls.

    Call once at startup. If Phoenix is down, spans are dropped with a warning.

    Args:
        settings: Application settings.
    """
    endpoint = settings.phoenix_collector_endpoint
    os.environ.setdefault("PHOENIX_COLLECTOR_ENDPOINT", endpoint)
    # Read when the Elasticsearch client is built, so set it before then.
    os.environ.setdefault(
        "OTEL_PYTHON_INSTRUMENTATION_ELASTICSEARCH_CAPTURE_SEARCH_QUERY", "raw"
    )

    from phoenix.otel import register

    project_name = settings.tracing_project_name
    register(project_name=project_name, auto_instrument=True, protocol="http/protobuf")
    logger.info(
        "Tracing enabled: project '%s' -> %s",
        project_name,
        os.environ["PHOENIX_COLLECTOR_ENDPOINT"],
    )


def get_tracer(name: str) -> OITracer:
    """Return a tracer that understands OpenInference span kinds.

    Safe at import time: it resolves to Phoenix once setup_tracing() runs.

    Args:
        name: The tracer's name.

    Returns:
        The tracer.
    """
    return OITracer(trace.get_tracer(name), config=TraceConfig())


def set_documents(
    span: OpenInferenceSpan,
    documents: Sequence[Mapping[str, object]],
    scores: Sequence[float] | None = None,
) -> None:
    """Record a ranked document list on a span.

    Args:
        span: The span to write to.
        documents: The documents, best first.
        scores: Their scores, if any.
    """
    for index, document in enumerate(documents):
        prefix = f"{SpanAttributes.RETRIEVAL_DOCUMENTS}.{index}.{DocumentAttributes.DOCUMENT_ID}"
        span.set_attribute(prefix, str(document.get("id", index)))

        content = " - ".join(
            str(document[field]) for field in DOCUMENT_FIELDS if document.get(field)
        )
        span.set_attribute(
            f"{SpanAttributes.RETRIEVAL_DOCUMENTS}.{index}."
            f"{DocumentAttributes.DOCUMENT_CONTENT}",
            content,
        )
        if scores is not None:
            span.set_attribute(
                f"{SpanAttributes.RETRIEVAL_DOCUMENTS}.{index}."
                f"{DocumentAttributes.DOCUMENT_SCORE}",
                scores[index],
            )

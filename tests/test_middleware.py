"""Tests for the spans that decision seams open."""

from __future__ import annotations

import pytest
from openinference.instrumentation import OITracer, TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from agent import middleware
from agent.event_store import RunState
from agent.middleware import CONTINUE, Decision, Middleware, MiddlewareRegistry, Stop


class _Passer(Middleware):
    """Let every run start."""

    def on_run_start(self, state: RunState, question: str) -> Decision:
        """Pass the run on.

        Args:
            state: The current run.
            question: The run's question.

        Returns:
            CONTINUE.
        """
        return CONTINUE


class _Stopper(Middleware):
    """Stop every run at the start."""

    def on_run_start(self, state: RunState, question: str) -> Decision:
        """Stop the run.

        Args:
            state: The current run.
            question: The run's question.

        Returns:
            A Stop.
        """
        return Stop("off topic")


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    """Send the middleware spans to memory instead of Phoenix.

    Args:
        monkeypatch: Replaces the module's tracer for one test.

    Returns:
        The exporter that holds the finished spans.
    """
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = OITracer(provider.get_tracer(__name__), config=TraceConfig())
    monkeypatch.setattr(middleware, "tracer", tracer)
    return exporter


def test_seam_with_middleware_gets_span(spans: InMemorySpanExporter) -> None:
    """A seam with middleware gets one span with its decision."""
    registry = (
        MiddlewareRegistry()
        .register_middleware(_Passer())
        .register_middleware(_Stopper(), cost=1)
    )

    registry.consult_seam("on_run_start", RunState.begin_run("q"), "q")

    [span] = spans.get_finished_spans()
    assert span.name == "on_run_start"
    assert span.attributes == {
        "openinference.span.kind": "GUARDRAIL",
        "middleware": ("_Passer", "_Stopper"),
        "decision": "stop",
        "decision.by": "_Stopper",
        "decision.detail": "off topic",
    }


def test_continue_span_names_middleware(spans: InMemorySpanExporter) -> None:
    """A Continue span still names the middleware that passed."""
    registry = MiddlewareRegistry().register_middleware(_Passer())

    registry.consult_seam("on_run_start", RunState.begin_run("q"), "q")

    [span] = spans.get_finished_spans()
    assert span.attributes == {
        "openinference.span.kind": "GUARDRAIL",
        "middleware": ("_Passer",),
        "decision": "continue",
    }


def test_empty_seam_gets_no_span(spans: InMemorySpanExporter) -> None:
    """A seam with nothing registered gets no span."""
    registry = MiddlewareRegistry().register_middleware(_Stopper())

    registry.consult_seam("before_model", RunState.begin_run("q"))

    assert spans.get_finished_spans() == ()

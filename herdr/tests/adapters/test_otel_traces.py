"""The OpenTelemetry adapter keeps the journal's timeline and the parent of every span."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from herdr_kit.adapters.otel_traces import TraceExportError, build_exporter, export_traces
from herdr_kit.flow.domain.events import FlowEvent
from herdr_kit.flow.domain.traces import trace_of

AT = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def test_spans_keep_their_times_attributes_and_root() -> None:
    trace = trace_of("demo@feat", [FlowEvent(AT, "qa", "gate", "ok", 0, duration_ms=1000)])
    assert trace is not None
    exporter = InMemorySpanExporter()

    assert export_traces([trace], exporter) == 2

    child, root = exporter.get_finished_spans()
    assert root.name == "herdr.flow"
    assert child.parent is not None
    assert child.parent.span_id == root.context.span_id
    assert child.end_time == int(AT.timestamp() * 1e9)
    assert child.start_time == child.end_time - 1_000_000_000
    assert dict(child.attributes or {})["herdr.action"] == "gate"
    assert root.resource.attributes["service.name"] == "herdr-flow"


def test_an_unknown_exporter_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown exporter"):
        build_exporter("zipkin", "http://x")


def test_export_traces_raises_when_exporter_returns_failure() -> None:
    class _FailingExporter(SpanExporter):
        def export(self, spans: object) -> SpanExportResult:
            return SpanExportResult.FAILURE

        def shutdown(self) -> None:
            return None

    trace = trace_of("demo@fail", [FlowEvent(AT, "owner", "arm", "ok")])
    assert trace is not None

    with pytest.raises(TraceExportError, match="failure"):
        export_traces([trace], _FailingExporter())

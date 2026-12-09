"""Emit :class:`~herdr_kit.flow.domain.traces.FlowTrace` spans through OpenTelemetry.

Needs ``opentelemetry-sdk`` (the ``observability`` dependency group; the ``dev`` group has it
for tests). The OTLP/HTTP exporter, for a local Arize Phoenix, needs
``opentelemetry-exporter-otlp-proto-http`` from the same group and is imported only when
asked for. Spans keep the times of the journal, so a past flow renders with its real
timeline.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry import trace as otel_trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor, SpanExporter

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from herdr_kit.flow.domain.traces import FlowTrace

SERVICE_NAME = "herdr-flow"
EXPORTERS = ("otlp", "console")


class TracingUnavailableError(RuntimeError):
    """The exporter's package is not installed in this environment."""


def build_exporter(kind: str, endpoint: str) -> SpanExporter:
    if kind == "console":
        return ConsoleSpanExporter()
    if kind == "otlp":
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # noqa: PLC0415 (optional dependency)
                OTLPSpanExporter,
            )
        except ImportError as exc:
            raise TracingUnavailableError(
                "the OTLP exporter is not installed: run `uv sync --group observability`"
            ) from exc
        return OTLPSpanExporter(endpoint=endpoint)
    raise ValueError(f"unknown exporter {kind!r} (have: {', '.join(EXPORTERS)})")


def _ns(moment: datetime) -> int:
    return int(moment.timestamp() * 1_000_000_000)


def export_traces(traces: Sequence[FlowTrace], exporter: SpanExporter) -> int:
    """Send every trace through ``exporter`` and flush it; returns the number of spans."""
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": SERVICE_NAME, "openinference.project.name": SERVICE_NAME}
        )
    )
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("herdr_kit")
    spans = 0
    for flow in traces:
        root = tracer.start_span(
            flow.root.name, start_time=_ns(flow.root.start), attributes=dict(flow.root.attributes)
        )
        context = otel_trace.set_span_in_context(root)
        for child in flow.children:
            span = tracer.start_span(
                child.name,
                context=context,
                start_time=_ns(child.start),
                attributes=dict(child.attributes),
            )
            span.end(end_time=_ns(child.end))
        root.end(end_time=_ns(flow.root.end))
        spans += flow.spans
    provider.shutdown()
    return spans

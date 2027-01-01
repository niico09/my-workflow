"""Emit :class:`~herdr_kit.flow.domain.traces.FlowTrace` spans through OpenTelemetry.

Needs ``opentelemetry-sdk`` (the ``observability`` or ``langsmith`` dependency group; the
``dev`` group has it for tests). The OTLP/HTTP exporter, for a local Arize Phoenix or
LangSmith's OTLP endpoint, needs ``opentelemetry-exporter-otlp-proto-http`` and is imported
only when asked for. Spans keep the times of the journal, so a past flow renders with its
real timeline.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from opentelemetry import trace as otel_trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.id_generator import IdGenerator
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from opentelemetry.sdk.trace import ReadableSpan

    from herdr_kit.flow.domain.traces import FlowTrace, SpanSpec

SERVICE_NAME = "herdr-flow"
EXPORTERS = ("otlp", "console")


class TracingUnavailableError(RuntimeError):
    """The exporter's package is not installed in this environment."""


class TraceExportError(RuntimeError):
    """The span exporter reported a failure while sending traces."""


def build_exporter(
    kind: str,
    endpoint: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout_s: float | None = None,
) -> SpanExporter:
    if kind == "console":
        return ConsoleSpanExporter()
    if kind == "otlp":
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # noqa: PLC0415 (optional dependency)
                OTLPSpanExporter,
            )
        except ImportError as exc:
            raise TracingUnavailableError(
                "the OTLP exporter is not installed: run `uv sync --group observability` "
                "or `uv sync --group langsmith`"
            ) from exc
        kwargs: dict[str, object] = {"endpoint": endpoint}
        if headers:
            kwargs["headers"] = dict(headers)
        if timeout_s is not None:
            kwargs["timeout"] = timeout_s
        return OTLPSpanExporter(**kwargs)  # type: ignore[arg-type]
    raise ValueError(f"unknown exporter {kind!r} (have: {', '.join(EXPORTERS)})")


def _ns(moment: datetime) -> int:
    return int(moment.timestamp() * 1_000_000_000)


def _deterministic_id(seed: str, hex_len: int) -> int:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:hex_len]
    value = int(digest, 16)
    return value or 1


def deterministic_trace_id(flow_id: str) -> int:
    """Stable 128-bit OTel trace id for a flow so incremental exports land in one trace."""
    return _deterministic_id(f"herdr-trace:{flow_id}", 32)


def deterministic_root_span_id(flow_id: str) -> int:
    """Stable 64-bit OTel root span id for a flow."""
    return _deterministic_id(f"herdr-root:{flow_id}", 16)


def deterministic_event_span_id(flow_id: str, index: int) -> int:
    """Stable 64-bit OTel span id for event ``index`` of a flow."""
    return _deterministic_id(f"herdr-event:{flow_id}:{index}", 16)


class _DeterministicIdGenerator(IdGenerator):
    def __init__(self, trace_id: int, span_ids: Sequence[int]) -> None:
        self._trace_id = trace_id
        self._span_ids = list(span_ids)
        self._pos = 0

    def generate_trace_id(self) -> int:
        return self._trace_id

    def generate_span_id(self) -> int:
        if self._pos < len(self._span_ids):
            val = self._span_ids[self._pos]
            self._pos += 1
            return val
        return _deterministic_id(f"herdr-extra:{self._trace_id}:{self._pos}", 16)


class _TrackingExporter(SpanExporter):
    """Wraps a SpanExporter to observe whether every export() call succeeded."""

    def __init__(self, inner: SpanExporter, *, shutdown_inner: bool = True) -> None:
        self._inner = inner
        self._shutdown_inner = shutdown_inner
        self.all_succeeded = True

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            result = self._inner.export(spans)
        except Exception:
            self.all_succeeded = False
            raise
        if result != SpanExportResult.SUCCESS:
            self.all_succeeded = False
        return result

    def shutdown(self) -> None:
        if self._shutdown_inner:
            self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


def export_traces(
    traces: Sequence[FlowTrace],
    exporter: SpanExporter,
    *,
    service_name: str = SERVICE_NAME,
    project_name: str | None = None,
) -> int:
    """Send every trace through ``exporter`` and flush it; returns the number of spans."""
    project = project_name or service_name
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": service_name, "openinference.project.name": project}
        )
    )
    tracker = _TrackingExporter(exporter)
    provider.add_span_processor(SimpleSpanProcessor(tracker))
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
    if not tracker.all_succeeded:
        raise TraceExportError("span exporter returned failure while exporting traces")
    return spans


def export_incremental_flow_spans(  # noqa: PLR0913 (explicit span batch parameters)
    flow_id: str,
    root_spec: SpanSpec | None,
    children: Sequence[tuple[int, SpanSpec]],
    exporter: SpanExporter,
    *,
    service_name: str = SERVICE_NAME,
    project_name: str | None = None,
    shutdown_exporter: bool = True,
) -> tuple[int, bool]:
    """Export only new spans for ``flow_id`` with deterministic trace & span IDs.

    When ``root_spec`` is provided (first batch, cursor == 0), emits the root span and
    parents ``children`` under it. Otherwise attaches ``children`` directly to the
    deterministic remote parent ``(trace_id, root_span_id)`` so all stages of one flow
    appear in the same LangSmith trace without duplicating earlier spans.

    Returns ``(spans_emitted, all_exports_succeeded)``.
    """
    if root_spec is None and not children:
        return 0, True

    trace_id = deterministic_trace_id(flow_id)
    root_span_id = deterministic_root_span_id(flow_id)
    span_ids: list[int] = []
    if root_spec is not None:
        span_ids.append(root_span_id)
    span_ids.extend(deterministic_event_span_id(flow_id, idx) for idx, _ in children)

    tracker = _TrackingExporter(exporter, shutdown_inner=shutdown_exporter)
    project = project_name or service_name
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": service_name, "openinference.project.name": project}
        ),
        id_generator=_DeterministicIdGenerator(trace_id, span_ids),
    )
    provider.add_span_processor(SimpleSpanProcessor(tracker))
    tracer = provider.get_tracer("herdr_kit")

    emitted = 0
    if root_spec is not None:
        root = tracer.start_span(
            root_spec.name,
            start_time=_ns(root_spec.start),
            attributes=dict(root_spec.attributes),
        )
        parent_ctx = otel_trace.set_span_in_context(root)
        for _idx, child in children:
            span = tracer.start_span(
                child.name,
                context=parent_ctx,
                start_time=_ns(child.start),
                attributes=dict(child.attributes),
            )
            span.end(end_time=_ns(child.end))
            emitted += 1
        root.end(end_time=_ns(root_spec.end))
        emitted += 1
    else:
        remote_parent = NonRecordingSpan(
            SpanContext(
                trace_id=trace_id,
                span_id=root_span_id,
                is_remote=True,
                trace_flags=TraceFlags(TraceFlags.SAMPLED),
            )
        )
        parent_ctx = otel_trace.set_span_in_context(remote_parent)
        for _idx, child in children:
            span = tracer.start_span(
                child.name,
                context=parent_ctx,
                start_time=_ns(child.start),
                attributes=dict(child.attributes),
            )
            span.end(end_time=_ns(child.end))
            emitted += 1

    provider.shutdown()
    return emitted, tracker.all_succeeded

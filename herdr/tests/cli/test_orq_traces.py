"""``herdr-orq traces`` reads the flows' journals and exports one trace per flow."""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from herdr_kit.adapters.fs_flow_state import FilesystemFlowStore
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.cli.orq import build_parser
from herdr_kit.cli.orq_traces import run_traces

if TYPE_CHECKING:
    import argparse
    from pathlib import Path


def args(
    state: Path,
    flow: str | None = None,
    exporter: str = "console",
    extra: list[str] | None = None,
) -> argparse.Namespace:
    argv = ["traces", "--flow-state-dir", str(state), "--exporter", exporter]
    if flow:
        argv.extend(["--flow", flow])
    if extra:
        argv.extend(extra)
    return build_parser().parse_args(argv)


def test_each_flow_with_events_becomes_one_trace(tmp_path: Path) -> None:
    store = FilesystemFlowStore(tmp_path)
    store.for_key("a@x").record_event("owner", "arm", "ok")
    store.for_key("a@x").record_event("qa", "gate", "ok", 0, duration_ms=10)
    store.for_key("b@y").record_event("owner", "arm", "ok")
    exporter = InMemorySpanExporter()
    lines: list[str] = []

    assert run_traces(args(tmp_path), lines.append, {}, exporter) == EXIT_OK

    assert lines == ["exported 5 span(s) from 2 flow(s) with events"]
    names = sorted(span.name for span in exporter.get_finished_spans())
    assert names == [
        "herdr.flow",
        "herdr.flow",
        "herdr.flow.arm",
        "herdr.flow.arm",
        "herdr.flow.gate",
    ]


def test_one_flow_can_be_chosen(tmp_path: Path) -> None:
    store = FilesystemFlowStore(tmp_path)
    store.for_key("a@x").record_event("owner", "arm", "ok")
    store.for_key("b@y").record_event("owner", "arm", "ok")
    exporter = InMemorySpanExporter()

    run_traces(args(tmp_path, "b@y"), lambda _line: None, {}, exporter)

    assert len(exporter.get_finished_spans()) == 2


def test_langsmith_exporter_is_silent_noop_without_key(tmp_path: Path) -> None:
    store = FilesystemFlowStore(tmp_path)
    store.for_key("a@x").record_event("owner", "arm", "ok")
    exporter = InMemorySpanExporter()
    lines: list[str] = []

    code = run_traces(
        args(tmp_path, exporter="langsmith", extra=["--config", str(tmp_path / "missing.json")]),
        lines.append,
        {},
        exporter,
    )

    assert code == EXIT_OK
    assert lines == ["langsmith: skipped (LANGSMITH_API_KEY not set or tracing disabled)"]
    assert exporter.get_finished_spans() == ()


def test_langsmith_exporter_sends_spans_when_key_set(tmp_path: Path) -> None:
    store = FilesystemFlowStore(tmp_path)
    store.for_key("a@x").record_event("owner", "arm", "ok")
    exporter = InMemorySpanExporter()
    lines: list[str] = []

    code = run_traces(
        args(
            tmp_path,
            exporter="langsmith",
            extra=["--project", "herdr-test", "--config", str(tmp_path / "missing.json")],
        ),
        lines.append,
        {"LANGSMITH_API_KEY": "lsv2_test_key_12345"},
        exporter,
    )

    assert code == EXIT_OK
    assert lines == ["exported 2 span(s) from 1 flow(s) to LangSmith"]
    spans = exporter.get_finished_spans()
    assert len(spans) == 2
    assert spans[0].resource.attributes["openinference.project.name"] == "herdr-test"


def test_langsmith_exporter_returns_error_when_export_fails(tmp_path: Path) -> None:
    class _FailingExporter(SpanExporter):
        def export(self, spans: object) -> SpanExportResult:
            return SpanExportResult.FAILURE

        def shutdown(self) -> None:
            return None

    store = FilesystemFlowStore(tmp_path)
    store.for_key("a@x").record_event("owner", "arm", "ok")
    lines: list[str] = []

    code = run_traces(
        args(tmp_path, exporter="langsmith", extra=["--config", str(tmp_path / "missing.json")]),
        lines.append,
        {"LANGSMITH_API_KEY": "lsv2_test_fail_key_999"},
        _FailingExporter(),
    )

    assert code == EXIT_USAGE
    assert lines == []

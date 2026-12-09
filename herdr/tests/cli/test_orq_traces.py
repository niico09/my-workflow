"""``herdr-orq traces`` reads the flows' journals and exports one trace per flow."""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from herdr_kit.adapters.fs_flow_state import FilesystemFlowStore
from herdr_kit.cli.exit_codes import EXIT_OK
from herdr_kit.cli.orq import build_parser
from herdr_kit.cli.orq_traces import run_traces

if TYPE_CHECKING:
    import argparse
    from pathlib import Path


def args(state: Path, flow: str | None = None) -> argparse.Namespace:
    argv = ["traces", "--flow-state-dir", str(state), "--exporter", "console"]
    return build_parser().parse_args([*argv, *(["--flow", flow] if flow else [])])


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

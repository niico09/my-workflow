"""``herdr-orq traces``: rebuild the flows' traces from their ``events.jsonl`` and export them.

Read-only over the flow state. Each flow becomes one trace (see
:mod:`herdr_kit.flow.domain.traces`); the default exporter sends them over OTLP/HTTP to a
local Arize Phoenix (``uv run --group observability phoenix serve``). OpenTelemetry is
imported only when the command runs, so the rest of herdr-orq works without it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.adapters.fs_flow_state import read_flow_events
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.flow.domain.traces import traces_of

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

    from opentelemetry.sdk.trace.export import SpanExporter

    from herdr_kit.cli.orq_report import SubParsers

DEFAULT_ENDPOINT = "http://127.0.0.1:6006/v1/traces"
"""Phoenix's OTLP/HTTP endpoint when it runs locally (``phoenix serve``)."""


def add_traces_parser(commands: SubParsers) -> None:
    traces = commands.add_parser(
        "traces", help="export the flows' traces (from events.jsonl) to Phoenix or the console"
    )
    traces.add_argument(
        "--flow-state-dir",
        default=None,
        help="flow state root (default $XDG_STATE_HOME/herdr/flow)",
    )
    traces.add_argument("--flow", default=None, help="only this flow key")
    traces.add_argument(
        "--exporter", choices=("otlp", "console"), default="otlp", help="where spans go"
    )
    traces.add_argument(
        "--endpoint",
        default=DEFAULT_ENDPOINT,
        help=f"OTLP/HTTP endpoint (default {DEFAULT_ENDPOINT})",
    )
    traces.set_defaults(parent=".")


def _state_root(args: argparse.Namespace, environ: Mapping[str, str]) -> Path:
    if args.flow_state_dir:
        return Path(args.flow_state_dir)
    base = environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "herdr" / "flow"


def run_traces(
    args: argparse.Namespace,
    out: Callable[[str], None] = print,
    environ: Mapping[str, str] | None = None,
    exporter: SpanExporter | None = None,
) -> int:
    logs = read_flow_events(_state_root(args, os.environ if environ is None else environ))
    if args.flow is not None:
        logs = {key: events for key, events in logs.items() if key == args.flow}
    traces = traces_of(logs)
    try:
        from herdr_kit.adapters.otel_traces import (  # noqa: PLC0415 (optional dependency)
            TracingUnavailableError,
            build_exporter,
            export_traces,
        )
    except ImportError:
        print(
            "herdr-orq: OpenTelemetry is not installed: run `uv sync --group observability`",
            file=sys.stderr,
        )
        return EXIT_USAGE
    try:
        chosen = exporter or build_exporter(args.exporter, args.endpoint)
    except TracingUnavailableError as exc:
        print(f"herdr-orq: {exc}", file=sys.stderr)
        return EXIT_USAGE
    spans = export_traces(traces, chosen)
    out(f"exported {spans} span(s) from {len(traces)} flow(s) with events")
    return EXIT_OK

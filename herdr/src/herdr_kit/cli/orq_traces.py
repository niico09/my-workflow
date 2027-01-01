"""``herdr-orq traces``: rebuild the flows' traces from their ``events.jsonl`` and export them.

Read-only over the flow state. Each flow becomes one trace (see
:mod:`herdr_kit.flow.domain.traces`); the default exporter sends them over OTLP/HTTP to a
local Arize Phoenix (``uv run --group observability phoenix serve``), and
``--exporter langsmith`` sends redacted OTLP/HTTP spans to LangSmith when
``LANGSMITH_API_KEY`` is set (silent no-op without a key). OpenTelemetry is imported only
when the command runs, so the rest of herdr-orq works without it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.adapters.flow_config_file import DEFAULT_CONFIG_PATH, load_optional_flow_config
from herdr_kit.adapters.fs_flow_state import read_flow_events
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.flow.domain.traces import FlowTrace, traces_of

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

    from opentelemetry.sdk.trace.export import SpanExporter

    from herdr_kit.cli.orq_report import SubParsers

DEFAULT_ENDPOINT = "http://127.0.0.1:6006/v1/traces"
"""Phoenix's OTLP/HTTP endpoint when it runs locally (``phoenix serve``)."""


def add_traces_parser(commands: SubParsers) -> None:
    traces = commands.add_parser(
        "traces",
        help="export the flows' traces (from events.jsonl) to Phoenix, LangSmith or the console",
    )
    traces.add_argument(
        "--flow-state-dir",
        default=None,
        help="flow state root (default $XDG_STATE_HOME/herdr/flow)",
    )
    traces.add_argument("--flow", default=None, help="only this flow key")
    traces.add_argument(
        "--exporter",
        choices=("otlp", "console", "langsmith"),
        default="otlp",
        help="where spans go (default: otlp)",
    )
    traces.add_argument(
        "--endpoint",
        default=None,
        help=(
            f"OTLP/HTTP endpoint (default {DEFAULT_ENDPOINT} for otlp, "
            "or $LANGSMITH_ENDPOINT for langsmith)"
        ),
    )
    traces.add_argument(
        "--project",
        default=None,
        help="LangSmith project name (overrides $LANGSMITH_PROJECT and flow.json)",
    )
    traces.add_argument(
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help=f"herdr-flow config for optional defaults.langsmith (default {DEFAULT_CONFIG_PATH})",
    )
    traces.set_defaults(parent=".")


def state_root(args: argparse.Namespace, environ: Mapping[str, str]) -> Path:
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
    env = os.environ if environ is None else environ
    logs = read_flow_events(state_root(args, env))
    if args.flow is not None:
        logs = {key: events for key, events in logs.items() if key == args.flow}
    traces = traces_of(logs)

    if args.exporter == "langsmith":
        return _run_langsmith(args, traces, env, out, exporter)

    try:
        from herdr_kit.adapters.otel_traces import (  # noqa: PLC0415 (optional dependency)
            TraceExportError,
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
    endpoint = args.endpoint or DEFAULT_ENDPOINT
    try:
        chosen = exporter or build_exporter(args.exporter, endpoint)
    except TracingUnavailableError as exc:
        print(f"herdr-orq: {exc}", file=sys.stderr)
        return EXIT_USAGE
    try:
        spans = export_traces(traces, chosen)
    except TraceExportError as exc:
        print(f"herdr-orq: trace export failed: {exc}", file=sys.stderr)
        return EXIT_USAGE
    out(f"exported {spans} span(s) from {len(traces)} flow(s) with events")
    return EXIT_OK


def _run_langsmith(
    args: argparse.Namespace,
    traces: list[FlowTrace],
    environ: Mapping[str, str],
    out: Callable[[str], None],
    exporter: SpanExporter | None,
) -> int:
    try:
        from herdr_kit.adapters.langsmith_traces import (  # noqa: PLC0415 (optional dependency)
            collect_secret_values,
            export_to_langsmith,
        )
        from herdr_kit.adapters.otel_traces import (  # noqa: PLC0415 (optional dependency)
            TraceExportError,
            TracingUnavailableError,
        )
        from herdr_kit.verification.domain.secrets import redact  # noqa: PLC0415 (optional dep)
    except ImportError:
        print(
            "herdr-orq: LangSmith OTel dependencies are not installed: "
            "run `uv sync --group langsmith`",
            file=sys.stderr,
        )
        return EXIT_USAGE

    config_path = getattr(args, "config", None)
    config = load_optional_flow_config(config_path) if config_path else None
    try:
        spans = export_to_langsmith(
            traces,
            environ,
            config=config,
            project=getattr(args, "project", None),
            endpoint=args.endpoint,
            exporter=exporter,
        )
    except (TracingUnavailableError, TraceExportError) as exc:
        secrets = collect_secret_values(environ)
        msg = redact(str(exc), secrets) if secrets else str(exc)
        print(f"herdr-orq: langsmith trace export failed: {msg}", file=sys.stderr)
        return EXIT_USAGE
    if spans is None:
        out("langsmith: skipped (LANGSMITH_API_KEY not set or tracing disabled)")
        return EXIT_OK
    out(f"exported {spans} span(s) from {len(traces)} flow(s) to LangSmith")
    return EXIT_OK

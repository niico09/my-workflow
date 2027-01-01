"""Optional LangSmith trace export over OpenTelemetry OTLP/HTTP.

LangSmith natively ingests OTLP/HTTP spans at ``{LANGSMITH_ENDPOINT}/otel/v1/traces`` with
``x-api-key`` and ``Langsmith-Project`` headers. Reusing :mod:`herdr_kit.adapters.otel_traces`
avoids duplicating span construction while keeping the journal as the single source of truth.

Activation is opt-in: without ``LANGSMITH_API_KEY`` (or with ``LANGSMITH_TRACING=false``),
every call is a silent no-op. Secrets are redacted from every span attribute before export
using :mod:`herdr_kit.verification.domain.secrets`, and the API key is never logged or
formatted into reprs.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from herdr_kit.adapters.flow_config_file import DEFAULT_CONFIG_PATH, load_optional_flow_config
from herdr_kit.adapters.otel_traces import (
    build_exporter,
    export_incremental_flow_spans,
    export_traces,
)
from herdr_kit.flow.domain.config import FlowConfig, LangSmithConfig
from herdr_kit.flow.domain.events import parse_log
from herdr_kit.flow.domain.traces import (
    SPAN_KIND,
    AttributeValue,
    FlowTrace,
    SpanSpec,
    event_span,
    flow_id,
)
from herdr_kit.verification.domain.secrets import (
    MASK,
    MIN_SECRET_LEN,
    is_secret_value,
    redact,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from pathlib import Path

    from opentelemetry.sdk.trace.export import SpanExporter

DEFAULT_LANGSMITH_ENDPOINT = "https://api.smith.langchain.com"
DEFAULT_LANGSMITH_PROJECT = "herdr-flow"
_FALSY_FLAGS = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True, slots=True)
class LangSmithSettings:
    """Resolved connection settings for LangSmith OTLP/HTTP export."""

    api_key: str
    project: str = DEFAULT_LANGSMITH_PROJECT
    endpoint: str = DEFAULT_LANGSMITH_ENDPOINT
    workspace_id: str | None = None

    @property
    def otlp_traces_endpoint(self) -> str:
        base = self.endpoint.rstrip("/")
        if base.endswith("/otel/v1/traces"):
            return base
        if base.endswith("/otel"):
            return f"{base}/v1/traces"
        return f"{base}/otel/v1/traces"

    def otlp_headers(self) -> dict[str, str]:
        headers = {
            "x-api-key": self.api_key,
            "Langsmith-Project": self.project,
        }
        if self.workspace_id:
            headers["X-Tenant-Id"] = self.workspace_id
        return headers

    def __repr__(self) -> str:
        return (
            f"LangSmithSettings(api_key={MASK!r}, project={self.project!r}, "
            f"endpoint={self.endpoint!r}, workspace_id={self.workspace_id!r})"
        )


def resolve_langsmith_settings(  # noqa: PLR0913 (optional overrides)
    environ: Mapping[str, str],
    config: FlowConfig | LangSmithConfig | None = None,
    *,
    project_override: str | None = None,
    endpoint_override: str | None = None,
    workspace_id_override: str | None = None,
    require_config_enabled: bool = False,
) -> LangSmithSettings | None:
    """Resolve LangSmith settings, or return ``None`` when disabled / unconfigured.

    When ``LANGSMITH_API_KEY`` is missing or blank, or ``LANGSMITH_TRACING`` is explicitly
    falsy, returns ``None`` (silent no-op). When ``require_config_enabled`` is true, also
    requires ``flow.json``'s ``defaults.langsmith.enabled`` to be true (unless
    ``LANGSMITH_TRACING`` is explicitly truthy).
    """
    api_key = environ.get("LANGSMITH_API_KEY", "").strip()
    if not api_key:
        return None

    tracing_flag = environ.get("LANGSMITH_TRACING", "").strip().lower()
    if tracing_flag in _FALSY_FLAGS:
        return None

    ls_cfg: LangSmithConfig | None = None
    if isinstance(config, FlowConfig):
        ls_cfg = config.langsmith
    elif isinstance(config, LangSmithConfig):
        ls_cfg = config

    if require_config_enabled and not tracing_flag and (ls_cfg is None or not ls_cfg.enabled):
        return None

    project = (
        (project_override.strip() if project_override else "")
        or environ.get("LANGSMITH_PROJECT", "").strip()
        or (ls_cfg.project if ls_cfg and ls_cfg.project else "")
        or DEFAULT_LANGSMITH_PROJECT
    )
    endpoint = (
        (endpoint_override.strip() if endpoint_override else "")
        or environ.get("LANGSMITH_ENDPOINT", "").strip()
        or (ls_cfg.endpoint if ls_cfg and ls_cfg.endpoint else "")
        or DEFAULT_LANGSMITH_ENDPOINT
    )
    workspace_id = (
        (workspace_id_override.strip() if workspace_id_override else "")
        or environ.get("LANGSMITH_WORKSPACE_ID", "").strip()
        or (ls_cfg.workspace_id if ls_cfg and ls_cfg.workspace_id else "")
        or None
    )
    return LangSmithSettings(
        api_key=api_key,
        project=project,
        endpoint=endpoint,
        workspace_id=workspace_id,
    )


def collect_secret_values(
    environ: Mapping[str, str],
    extra_secrets: Iterable[str] = (),
) -> frozenset[str]:
    """Collect secret values from ``environ`` and ``extra_secrets`` for trace redaction."""
    values: set[str] = set()
    for key, value in environ.items():
        if len(value) >= MIN_SECRET_LEN and is_secret_value(key, value):
            values.add(value)
    for item in extra_secrets:
        if len(item) >= MIN_SECRET_LEN:
            values.add(item)
    api_key = environ.get("LANGSMITH_API_KEY", "").strip()
    if len(api_key) >= MIN_SECRET_LEN:
        values.add(api_key)
    return frozenset(values)


def _redact_span(span: SpanSpec, secrets: frozenset[str]) -> SpanSpec:
    if not secrets:
        return span
    cleaned: dict[str, AttributeValue] = {
        key: redact(val, secrets) if isinstance(val, str) else val
        for key, val in span.attributes.items()
    }
    return SpanSpec(span.name, span.start, span.end, cleaned)


def redact_traces(traces: Sequence[FlowTrace], secrets: frozenset[str]) -> list[FlowTrace]:
    """Return copies of ``traces`` with every string span attribute redacted."""
    if not secrets:
        return list(traces)
    return [
        FlowTrace(
            flow.flow_id,
            _redact_span(flow.root, secrets),
            tuple(_redact_span(child, secrets) for child in flow.children),
        )
        for flow in traces
    ]


def build_langsmith_exporter(settings: LangSmithSettings) -> SpanExporter:
    """Build an OTLP/HTTP span exporter targeting LangSmith."""
    return build_exporter(
        "otlp",
        settings.otlp_traces_endpoint,
        headers=settings.otlp_headers(),
    )


def export_to_langsmith(  # noqa: PLR0913 (optional overrides and test injection)
    traces: Sequence[FlowTrace],
    environ: Mapping[str, str],
    *,
    config: FlowConfig | LangSmithConfig | None = None,
    project: str | None = None,
    endpoint: str | None = None,
    exporter: SpanExporter | None = None,
    extra_secrets: Iterable[str] = (),
    require_config_enabled: bool = False,
) -> int | None:
    """Export ``traces`` to LangSmith if enabled; returns span count or ``None`` on no-op."""
    settings = resolve_langsmith_settings(
        environ,
        config,
        project_override=project,
        endpoint_override=endpoint,
        require_config_enabled=require_config_enabled,
    )
    if settings is None:
        return None
    secrets = collect_secret_values(environ, extra_secrets)
    safe_traces = redact_traces(traces, secrets)
    chosen = exporter or build_langsmith_exporter(settings)
    return export_traces(safe_traces, chosen, project_name=settings.project)


LIVE_EXPORT_TIMEOUT_S = 2.0
CURSOR_FILENAME = "langsmith_cursor"
_warned_live_error = [False]


def _read_cursor(cursor_file: Path) -> int:
    try:
        raw = cursor_file.read_text(encoding="utf-8").strip()
        value = int(raw)
        return max(value, 0)
    except OSError, ValueError:
        return 0


def _write_cursor(cursor_file: Path, count: int) -> None:
    cursor_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = cursor_file.with_suffix(".tmp")
    tmp.write_text(f"{count}\n", encoding="utf-8")
    tmp.replace(cursor_file)


def _warn_once(message: str, secrets: frozenset[str], err: Callable[[str], None] | None) -> None:
    if _warned_live_error[0]:
        return
    _warned_live_error[0] = True
    safe = redact(message, secrets) if secrets else message
    if err is not None:
        err(safe)
    else:
        print(safe, file=sys.stderr)


def reset_live_warning_state() -> None:
    """Reset the once-per-process live-export warning gate (intended for tests)."""
    _warned_live_error[0] = False


class LiveLangSmithSink:
    """Best-effort incremental LangSmith OTLP sink for ``herdr-flow`` events.

    Exports only events after the persisted ``langsmith_cursor`` index using deterministic
    OTel trace/span IDs so spans from the same flow attach to one LangSmith trace without
    duplicates. Uses a short HTTP timeout and never raises into the flow.
    """

    def __init__(  # noqa: PLR0913 (configuration and test injection)
        self,
        environ: Mapping[str, str] | None = None,
        *,
        config: FlowConfig | LangSmithConfig | None = None,
        config_path: str | None = None,
        exporter: SpanExporter | None = None,
        timeout_s: float = LIVE_EXPORT_TIMEOUT_S,
        err: Callable[[str], None] | None = None,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        self._environ = environ
        self._config = config
        self._config_path = config_path
        self._exporter = exporter
        self._timeout_s = timeout_s
        self._err = err
        self._extra_secrets = tuple(extra_secrets)

    def _resolved_config(self, env: Mapping[str, str]) -> FlowConfig | LangSmithConfig | None:
        if self._config is not None:
            return self._config
        path = self._config_path or env.get("HERDR_FLOW_CONFIG") or DEFAULT_CONFIG_PATH
        try:
            return load_optional_flow_config(path)
        except Exception:  # noqa: BLE001 (best-effort config read must never break flow)
            return None

    def on_event_recorded(self, flow_key: str, state_root: Path) -> None:
        env = os.environ if self._environ is None else self._environ
        cfg = self._resolved_config(env)
        settings = resolve_langsmith_settings(env, cfg, require_config_enabled=True)
        if settings is None:
            return

        events_file = state_root / "events.jsonl"
        cursor_file = state_root / CURSOR_FILENAME
        try:
            events = parse_log(events_file.read_text(encoding="utf-8"))
        except OSError:
            return

        cursor = _read_cursor(cursor_file)
        if cursor >= len(events):
            return

        secrets = collect_secret_values(env, self._extra_secrets)
        fid = flow_id(flow_key)
        new_children: list[tuple[int, SpanSpec]] = []
        for idx in range(cursor, len(events)):
            span = _redact_span(event_span(events[idx]), secrets)
            new_children.append((idx, span))

        root_spec: SpanSpec | None = None
        if cursor == 0:
            first_span = new_children[0][1]
            last_span = new_children[-1][1]
            root_spec = _redact_span(
                SpanSpec(
                    "herdr.flow",
                    first_span.start,
                    last_span.end,
                    {
                        SPAN_KIND: "CHAIN",
                        "herdr.flow.id": fid,
                        "herdr.flow.events": len(events),
                    },
                ),
                secrets,
            )

        try:
            chosen = self._exporter or build_exporter(
                "otlp",
                settings.otlp_traces_endpoint,
                headers=settings.otlp_headers(),
                timeout_s=self._timeout_s,
            )
            _emitted, ok = export_incremental_flow_spans(
                fid,
                root_spec,
                new_children,
                chosen,
                project_name=settings.project,
                shutdown_exporter=self._exporter is None,
            )
        except Exception as exc:  # noqa: BLE001 (best-effort live export must never break flow)
            _warn_once(
                f"herdr-flow: langsmith live trace export failed (continuing): {exc}",
                secrets,
                self._err,
            )
            return

        if not ok:
            _warn_once(
                "herdr-flow: langsmith live trace export returned failure (continuing)",
                secrets,
                self._err,
            )
            return

        try:
            _write_cursor(cursor_file, len(events))
        except OSError:
            return


def default_live_sink(environ: Mapping[str, str] | None = None) -> LiveLangSmithSink | None:
    """Return a :class:`LiveLangSmithSink` when ``LANGSMITH_API_KEY`` is set, else ``None``."""
    env = os.environ if environ is None else environ
    if not env.get("LANGSMITH_API_KEY", "").strip():
        return None
    return LiveLangSmithSink(environ=environ)

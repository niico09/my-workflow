"""LangSmith OTLP trace adapter: opt-in, secret-redacted, never leaks keys."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.adapters.langsmith_traces import (
    DEFAULT_LANGSMITH_ENDPOINT,
    DEFAULT_LANGSMITH_PROJECT,
    LiveLangSmithSink,
    export_to_langsmith,
    reset_live_warning_state,
    resolve_langsmith_settings,
)
from herdr_kit.flow.domain.config import FlowConfig
from herdr_kit.flow.domain.errors import ConfigError
from herdr_kit.flow.domain.events import FlowEvent
from herdr_kit.flow.domain.traces import FlowTrace, SpanSpec, trace_of

if TYPE_CHECKING:
    from pathlib import Path

AT = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def _sample_config(langsmith_block: object) -> FlowConfig:
    return FlowConfig.from_document(
        {
            "defaults": {"langsmith": langsmith_block},
            "repos": {"demo": {"worker": "demo-dev"}},
        },
        "flow.json",
    )


def test_silent_noop_without_api_key() -> None:
    trace = trace_of("demo@feat", [FlowEvent(AT, "owner", "arm", "ok")])
    assert trace is not None
    exporter = InMemorySpanExporter()

    result = export_to_langsmith([trace], {}, exporter=exporter)

    assert result is None
    assert exporter.get_finished_spans() == ()


def test_tracing_flag_false_disables_export() -> None:
    env = {"LANGSMITH_API_KEY": "lsv2_secret_key_value", "LANGSMITH_TRACING": "false"}
    assert resolve_langsmith_settings(env) is None


def test_settings_endpoint_headers_and_redacted_repr() -> None:
    api_val = "lsv2_pt_super_secret_token_999"
    settings = resolve_langsmith_settings(
        {
            "LANGSMITH_API_KEY": api_val,
            "LANGSMITH_PROJECT": "herdr-prod",
            "LANGSMITH_ENDPOINT": "https://eu.api.smith.langchain.com/",
        }
    )
    assert settings is not None
    assert settings.otlp_traces_endpoint == "https://eu.api.smith.langchain.com/otel/v1/traces"
    assert settings.otlp_headers() == {
        "x-api-key": api_val,
        "Langsmith-Project": "herdr-prod",
    }
    assert api_val not in repr(settings)


def test_defaults_from_flow_config_and_env_precedence() -> None:
    cfg = _sample_config(
        {
            "enabled": True,
            "project": "from-config",
            "endpoint": "https://eu.api.smith.langchain.com",
        }
    )
    settings = resolve_langsmith_settings({"LANGSMITH_API_KEY": "lsv2_test_key_123"}, cfg)
    assert settings is not None
    assert settings.project == "from-config"
    assert settings.endpoint == "https://eu.api.smith.langchain.com"

    overridden = resolve_langsmith_settings(
        {"LANGSMITH_API_KEY": "lsv2_test_key_123", "LANGSMITH_PROJECT": "from-env"},
        cfg,
        project_override="from-cli",
    )
    assert overridden is not None
    assert overridden.project == "from-cli"


def test_require_config_enabled_respects_flow_json() -> None:
    cfg = _sample_config({"enabled": False})
    env = {"LANGSMITH_API_KEY": "lsv2_test_key_123"}
    assert resolve_langsmith_settings(env, cfg, require_config_enabled=True) is None

    enabled_cfg = _sample_config({"enabled": True})
    settings = resolve_langsmith_settings(env, enabled_cfg, require_config_enabled=True)
    assert settings is not None
    assert settings.project == DEFAULT_LANGSMITH_PROJECT
    assert settings.endpoint == DEFAULT_LANGSMITH_ENDPOINT


def test_flow_config_rejects_api_key_in_file() -> None:
    cfg = _sample_config({"enabled": True, "api_key": "lsv2_never_put_here"})
    with pytest.raises(ConfigError, match="LANGSMITH_API_KEY"):
        _ = cfg.langsmith


def test_export_redacts_secrets_in_span_attributes() -> None:
    api_val = "lsv2_pt_never_leak_this_key"
    gh_val = "ghp_super_secret_database_token_42"
    trace = FlowTrace(
        flow_id="abc123def456",
        root=SpanSpec(
            "herdr.flow",
            AT,
            AT,
            {"herdr.flow.id": "abc123def456", "herdr.note": f"used {api_val} and {gh_val}"},
        ),
        children=(
            SpanSpec(
                "herdr.flow.gate",
                AT,
                AT,
                {"herdr.result": f"failed with {gh_val}"},
            ),
        ),
    )
    exporter = InMemorySpanExporter()
    env = {"LANGSMITH_API_KEY": api_val, "GITHUB_TOKEN": gh_val}

    spans = export_to_langsmith([trace], env, exporter=exporter)

    assert spans == 2
    finished = exporter.get_finished_spans()
    assert len(finished) == 2
    for span in finished:
        attrs = dict(span.attributes or {})
        for value in attrs.values():
            if isinstance(value, str):
                assert api_val not in value
                assert gh_val not in value


def test_live_sink_exports_incrementally_without_duplicates_in_one_trace(tmp_path: Path) -> None:

    reset_live_warning_state()
    exporter = InMemorySpanExporter()
    cfg = _sample_config({"enabled": True, "project": "herdr-live"})
    sink = LiveLangSmithSink(
        {"LANGSMITH_API_KEY": "lsv2_live_key_12345"},
        config=cfg,
        exporter=exporter,
    )
    state = FilesystemFlowState(tmp_path, "demo@feat", trace_sink=sink)

    state.record_event("owner", "arm", "ok")
    spans_after_1 = exporter.get_finished_spans()
    assert len(spans_after_1) == 2
    root_span = next(s for s in spans_after_1 if s.name == "herdr.flow")
    arm_span = next(s for s in spans_after_1 if s.name == "herdr.flow.arm")
    assert arm_span.parent is not None
    assert arm_span.parent.span_id == root_span.context.span_id

    # Re-running sink with no new events is a strict no-op (zero duplicates)
    sink.on_event_recorded("demo@feat", state.root)
    assert len(exporter.get_finished_spans()) == 2

    # Stage 2: gate -> emits ONLY the new gate span, parented to the SAME trace_id & root_span_id
    state.record_event("qa", "gate", "ok", 0, duration_ms=120)
    spans_after_2 = exporter.get_finished_spans()
    assert len(spans_after_2) == 3
    gate_span = spans_after_2[-1]
    assert gate_span.name == "herdr.flow.gate"
    assert gate_span.context.trace_id == root_span.context.trace_id
    assert gate_span.parent is not None
    assert gate_span.parent.span_id == root_span.context.span_id
    assert state.langsmith_cursor_file.read_text(encoding="utf-8").strip() == "2"


def test_live_sink_network_failure_does_not_break_flow_and_does_not_advance_cursor(
    tmp_path: Path,
) -> None:

    class _FailingExporter(SpanExporter):
        def export(self, spans: object) -> SpanExportResult:
            raise ConnectionError("network down with lsv2_live_fail_key_999")

        def shutdown(self) -> None:
            return None

    reset_live_warning_state()
    warnings: list[str] = []
    api_val = "lsv2_live_fail_key_999"
    sink = LiveLangSmithSink(
        {"LANGSMITH_API_KEY": api_val, "LANGSMITH_TRACING": "true"},
        exporter=_FailingExporter(),
        err=warnings.append,
    )
    state = FilesystemFlowState(tmp_path, "demo@broken", trace_sink=sink)

    state.record_event("owner", "arm", "ok")
    state.record_event("qa", "gate", "ok", 0)

    assert len(state.events()) == 2
    assert not state.langsmith_cursor_file.exists()
    assert len(warnings) == 1
    assert api_val not in warnings[0]


def test_live_sink_noop_without_key_or_disabled_config(tmp_path: Path) -> None:

    exporter = InMemorySpanExporter()
    sink_no_key = LiveLangSmithSink({}, config=_sample_config({"enabled": True}), exporter=exporter)
    state = FilesystemFlowState(tmp_path, "demo@noop", trace_sink=sink_no_key)
    state.record_event("owner", "arm", "ok")
    assert exporter.get_finished_spans() == ()
    assert not state.langsmith_cursor_file.exists()

    sink_disabled = LiveLangSmithSink(
        {"LANGSMITH_API_KEY": "lsv2_test_key_123"},
        config=_sample_config({"enabled": False}),
        exporter=exporter,
    )
    sink_disabled.on_event_recorded("demo@noop", state.root)
    assert exporter.get_finished_spans() == ()


def test_workspace_id_adds_tenant_header_and_supports_aws_endpoint() -> None:
    api_val = "lsv2_sk_aws_test_key_999"
    ws_id = "35bf9b19-6eda-4411-b3d6-b261206de254"
    settings = resolve_langsmith_settings(
        {
            "LANGSMITH_API_KEY": api_val,
            "LANGSMITH_ENDPOINT": "https://aws.api.smith.langchain.com",
            "LANGSMITH_WORKSPACE_ID": ws_id,
            "LANGSMITH_PROJECT": "herdr-flow",
        }
    )
    assert settings is not None
    assert settings.otlp_traces_endpoint == "https://aws.api.smith.langchain.com/otel/v1/traces"
    assert settings.otlp_headers() == {
        "x-api-key": api_val,
        "Langsmith-Project": "herdr-flow",
        "X-Tenant-Id": ws_id,
    }
    assert api_val not in repr(settings)

    # Also resolves workspace_id from flow.json defaults.langsmith
    cfg = _sample_config({"enabled": True, "workspace_id": ws_id})
    from_cfg = resolve_langsmith_settings({"LANGSMITH_API_KEY": api_val}, cfg)
    assert from_cfg is not None
    assert from_cfg.workspace_id == ws_id
    assert from_cfg.otlp_headers()["X-Tenant-Id"] == ws_id

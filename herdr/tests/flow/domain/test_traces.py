"""Traces are rebuilt from the journal: one root per flow, one span per event."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from herdr_kit.flow.domain.events import FlowEvent
from herdr_kit.flow.domain.traces import flow_id, trace_of, traces_of

AT = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
KEY = "client-repo@acme-45-login"


def test_a_timed_event_spans_the_stage_it_measured_and_ends_at_the_event() -> None:
    trace = trace_of(KEY, [FlowEvent(AT, "qa", "gate", "ok", 1, duration_ms=2500)])

    assert trace is not None
    (span,) = trace.children
    assert (span.name, span.start, span.end) == ("herdr.flow.gate", AT - timedelta(seconds=2.5), AT)
    assert span.attributes["openinference.span.kind"] == "AGENT"
    assert span.attributes["herdr.round"] == 1


def test_an_untimed_event_is_an_instant_and_says_so() -> None:
    trace = trace_of(KEY, [FlowEvent(AT, "qa", "verdict", "pass")])

    assert trace is not None
    (span,) = trace.children
    assert span.start == span.end == AT
    assert span.attributes["herdr.duration_known"] is False
    assert span.attributes["openinference.span.kind"] == "CHAIN"


def test_the_root_covers_every_span_and_never_names_the_flow_key() -> None:
    events = [
        FlowEvent(AT, "owner", "arm", "ok"),
        FlowEvent(AT + timedelta(minutes=5), "flow", "review", "fail", 0, duration_ms=60_000),
    ]

    trace = trace_of(KEY, events)

    assert trace is not None
    assert (trace.root.start, trace.root.end) == (AT, AT + timedelta(minutes=5))
    assert trace.root.attributes["herdr.flow.id"] == flow_id(KEY) != KEY
    rendered = repr(trace)
    assert "client-repo" not in rendered
    assert "acme" not in rendered


def test_tokens_become_gen_ai_and_openinference_counts_only_when_reported() -> None:
    reported = trace_of(KEY, [FlowEvent(AT, "qa", "gate", "ok", input_tokens=7, output_tokens=2)])
    silent = trace_of(KEY, [FlowEvent(AT, "qa", "gate", "ok")])

    assert reported is not None
    assert silent is not None
    attributes = reported.children[0].attributes
    assert attributes["gen_ai.usage.input_tokens"] == attributes["llm.token_count.prompt"] == 7
    assert attributes["llm.token_count.completion"] == 2
    assert "gen_ai.usage.input_tokens" not in silent.children[0].attributes


def test_flows_without_events_have_no_trace() -> None:
    assert traces_of({"a": [], "b": [FlowEvent(AT, "owner", "arm", "ok")]})[0].spans == 2
    assert trace_of(KEY, []) is None

"""Spans derived from a flow's ``events.jsonl``: the journal stays the only record.

A trace is rebuilt from the events on demand (``herdr-orq traces``), never written next to
the journal. Each flow becomes one trace: a root ``herdr.flow`` span from its first to its
last event, and one child span per event. A timed event (``duration_ms``) spans the stage
it measured, ending at the event's time; an untimed one is an instant.

Attributes follow the OpenInference conventions Phoenix renders (``openinference.span.kind``,
``llm.token_count.*``) plus the OpenTelemetry ``gen_ai.usage.*`` token counts, and carry only
what the event carries. The flow key is replaced by a short hash: a key names a repository
and a branch, which may be a client's.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from herdr_kit.flow.domain.events import FlowEvent

type AttributeValue = str | int | bool
SPAN_KIND = "openinference.span.kind"
AGENT_ACTIONS = frozenset({"gate", "round"})
"""Actions that are a prompt to an agent (a gate or the developer)."""


@dataclass(frozen=True, slots=True)
class SpanSpec:
    name: str
    start: datetime
    end: datetime
    attributes: Mapping[str, AttributeValue] = field(default_factory=dict[str, AttributeValue])


@dataclass(frozen=True, slots=True)
class FlowTrace:
    flow_id: str
    root: SpanSpec
    children: tuple[SpanSpec, ...]

    @property
    def spans(self) -> int:
        return 1 + len(self.children)


def flow_id(key: str) -> str:
    """A stable, non-reversible id for a flow key (12 hex chars of its SHA-256)."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def event_span(event: FlowEvent) -> SpanSpec:
    end = event.at
    start = end if event.duration_ms is None else end - timedelta(milliseconds=event.duration_ms)
    attributes: dict[str, AttributeValue] = {
        SPAN_KIND: "AGENT" if event.action in AGENT_ACTIONS else "CHAIN",
        "herdr.actor": event.actor,
        "herdr.action": event.action,
        "herdr.result": event.result,
        "herdr.duration_known": event.duration_ms is not None,
    }
    if event.round is not None:
        attributes["herdr.round"] = event.round
    if event.input_tokens is not None:
        attributes["gen_ai.usage.input_tokens"] = event.input_tokens
        attributes["llm.token_count.prompt"] = event.input_tokens
    if event.output_tokens is not None:
        attributes["gen_ai.usage.output_tokens"] = event.output_tokens
        attributes["llm.token_count.completion"] = event.output_tokens
    return SpanSpec(f"herdr.flow.{event.action}", start, end, attributes)


def trace_of(key: str, events: Sequence[FlowEvent]) -> FlowTrace | None:
    """The flow's trace, or ``None`` for a flow without events."""
    if not events:
        return None
    children = tuple(event_span(event) for event in sorted(events, key=lambda e: e.at))
    identifier = flow_id(key)
    root = SpanSpec(
        "herdr.flow",
        min(child.start for child in children),
        max(child.end for child in children),
        {SPAN_KIND: "CHAIN", "herdr.flow.id": identifier, "herdr.flow.events": len(children)},
    )
    return FlowTrace(identifier, root, children)


def traces_of(logs: Mapping[str, Sequence[FlowEvent]]) -> list[FlowTrace]:
    return [trace for key in sorted(logs) if (trace := trace_of(key, logs[key])) is not None]

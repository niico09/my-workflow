"""The per-flow event log: who asked, what ran, how it ended, and how long it took.

One line per event in ``<flow state>/events.jsonl``. An event is *metadata only*: a time, an
actor name, an action from a closed list, a result from a closed list and, optionally, a
round number, a duration in milliseconds and the input/output token counts a backend
reported. There is no field that could carry a prompt, a diff, a finding or a secret, and
:func:`parse_line` drops any line that is not this shape (and any optional count that is
not a plain bounded integer), so a hand edited or foreign file cannot smuggle text into a
report or a trace.

This file is the flow's only journal: traces (:mod:`herdr_kit.flow.domain.traces`) and the
report are derived from it, never written next to it.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import cast

ACTIONS = frozenset(
    {
        "arm",
        "post",
        "verdict",
        "review",
        "gate",
        "precheck",
        "tests",
        "scope",
        "worktree",
        "round",
        "cap",
        "delivery",
        "accept-delivery",
        "reset",
    }
)
RESULTS = frozenset(
    {
        "ok",
        "pass",
        "fail",
        "blocked",
        "sent",
        "error",
        "warn",
        "capped",
        "asked",
        "issue",
        "accepted",
        "waived",
    }
)
OTHER_ACTOR = "other"
_ACTOR = re.compile(r"[a-z0-9][a-z0-9_.-]{0,31}")
MAX_ROUND = 10_000
MAX_DURATION_MS = 7 * 24 * 3600 * 1000
"""A week: longer than any gate, round or review cycle can wait."""
MAX_TOKENS = 1_000_000_000


class InvalidEventError(ValueError):
    """An event outside the closed vocabulary."""


def _check_count(name: str, value: int | None, limit: int) -> None:
    if value is not None and not 0 <= value <= limit:
        raise InvalidEventError(f"{name} out of range: {value!r}")


@dataclass(frozen=True, slots=True)
class FlowEvent:
    at: datetime
    """When the event ended (for a timed event, the end of the stage)."""
    actor: str
    action: str
    result: str
    round: int | None = None
    duration_ms: int | None = None
    """Wall time of the stage, when it was measured (a gate's prompt, a round, a review)."""
    input_tokens: int | None = None
    output_tokens: int | None = None
    """Token counts only when the backend reported them; never estimated."""

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise InvalidEventError(f"unknown event action {self.action!r}")
        if self.result not in RESULTS:
            raise InvalidEventError(f"unknown event result {self.result!r}")
        _check_count("round", self.round, MAX_ROUND)
        _check_count("duration_ms", self.duration_ms, MAX_DURATION_MS)
        _check_count("input_tokens", self.input_tokens, MAX_TOKENS)
        _check_count("output_tokens", self.output_tokens, MAX_TOKENS)
        if self.at.tzinfo is None:
            raise InvalidEventError("event time must carry a timezone")

    def to_line(self) -> str:
        document: dict[str, str | int] = {
            "at": self.at.isoformat(timespec="seconds"),
            "actor": normalize_actor(self.actor),
            "action": self.action,
            "result": self.result,
        }
        optional = {
            "round": self.round,
            "duration_ms": self.duration_ms,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }
        document.update({key: value for key, value in optional.items() if value is not None})
        return json.dumps(document, separators=(",", ":"), ensure_ascii=True)


def normalize_actor(name: str) -> str:
    """An agent, gate role or ``owner``/``flow``; anything else is recorded as ``other``."""
    return name if _ACTOR.fullmatch(name) else OTHER_ACTOR


def _count(value: object, limit: int) -> int | None:
    """A bounded non-negative integer, else ``None`` (the key is dropped, not the line)."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= limit:
        return value
    return None


def parse_line(line: str) -> FlowEvent | None:
    """The event on one line, or ``None`` for anything that is not exactly an event."""
    try:
        loaded: object = json.loads(line)
    except ValueError:
        return None
    if not isinstance(loaded, dict):
        return None
    document = cast("dict[str, object]", loaded)
    at, actor, action, result = (document.get(key) for key in ("at", "actor", "action", "result"))
    round_number = document.get("round")
    if not (
        isinstance(at, str)
        and isinstance(actor, str)
        and isinstance(action, str)
        and isinstance(result, str)
    ):
        return None
    if round_number is not None and (
        not isinstance(round_number, int) or isinstance(round_number, bool)
    ):
        return None
    try:
        return FlowEvent(
            datetime.fromisoformat(at),
            normalize_actor(actor),
            action,
            result,
            round_number,
            duration_ms=_count(document.get("duration_ms"), MAX_DURATION_MS),
            input_tokens=_count(document.get("input_tokens"), MAX_TOKENS),
            output_tokens=_count(document.get("output_tokens"), MAX_TOKENS),
        )
    except ValueError:
        return None


def parse_log(text: str) -> list[FlowEvent]:
    events = (parse_line(line) for line in text.splitlines() if line.strip())
    return [event for event in events if event is not None]


@dataclass(frozen=True, slots=True)
class StageTiming:
    """How long one action took across the logs, from the events that carry a duration."""

    action: str
    events: int
    timed: int
    total_ms: int
    max_ms: int | None

    @property
    def mean_ms(self) -> float | None:
        return self.total_ms / self.timed if self.timed else None

    def to_document(self) -> dict[str, object]:
        return {
            "events": self.events,
            "timed": self.timed,
            "mean_ms": None if self.mean_ms is None else round(self.mean_ms),
            "max_ms": self.max_ms,
        }


@dataclass(frozen=True, slots=True)
class FlowOutcomes:
    """How the flows ended, per flow: the outcome evals ``herdr-orq report --flows`` prints.

    Each pair is a count and its denominator, so the report can print a rate and say
    ``n/d`` when nothing could be counted.
    """

    reviews: int = 0
    reviews_passed: int = 0
    reviews_blocked: int = 0
    gate_calls: int = 0
    gate_errors: int = 0
    flows_reviewed: int = 0
    flows_first_review_passed: int = 0
    flows_with_rounds: int = 0
    flows_capped: int = 0
    rounds_total: int = 0
    """Sum over flows of the highest correction round each flow sent."""
    flows_asked_delivery: int = 0
    flows_delivered: int = 0
    """Flows whose PR passed the delivery checks (open, with the card key) or the owner accepted."""
    flows_delivery_blocked: int = 0
    """Flows whose PR was refused at least once (no key in the title, merged, closed)."""

    def to_document(self) -> dict[str, int]:
        return {
            "reviews": self.reviews,
            "reviews_passed": self.reviews_passed,
            "reviews_blocked": self.reviews_blocked,
            "gate_calls": self.gate_calls,
            "gate_errors": self.gate_errors,
            "flows_reviewed": self.flows_reviewed,
            "flows_first_review_passed": self.flows_first_review_passed,
            "flows_with_rounds": self.flows_with_rounds,
            "flows_capped": self.flows_capped,
            "rounds_total": self.rounds_total,
            "flows_asked_delivery": self.flows_asked_delivery,
            "flows_delivered": self.flows_delivered,
            "flows_delivery_blocked": self.flows_delivery_blocked,
        }


def outcomes(logs: dict[str, list[FlowEvent]]) -> FlowOutcomes:
    """Per-flow outcomes; a flow counts once for each ``flows_*`` figure."""
    totals: Counter[str] = Counter()
    for events in logs.values():
        ordered = sorted(events, key=lambda e: e.at)
        reviews = [e for e in ordered if e.action == "review"]
        totals["reviews"] += len(reviews)
        totals["reviews_passed"] += sum(e.result == "pass" for e in reviews)
        totals["reviews_blocked"] += sum(e.result == "blocked" for e in reviews)
        gates = [e for e in ordered if e.action == "gate"]
        totals["gate_calls"] += len(gates)
        totals["gate_errors"] += sum(e.result == "error" for e in gates)
        finished = [e for e in reviews if e.result in {"pass", "fail"}]
        if finished:
            totals["flows_reviewed"] += 1
            totals["flows_first_review_passed"] += finished[0].result == "pass"
        rounds = [e.round or 0 for e in ordered if e.action == "round" and e.result == "sent"]
        if rounds:
            totals["flows_with_rounds"] += 1
            totals["rounds_total"] += max(rounds)
        totals["flows_capped"] += any(e.action == "cap" for e in ordered)
        delivery = [e for e in ordered if e.action in {"delivery", "accept-delivery"}]
        if delivery:
            totals["flows_asked_delivery"] += 1
            totals["flows_delivered"] += any(e.result == "accepted" for e in delivery)
            totals["flows_delivery_blocked"] += any(e.result == "issue" for e in delivery)
    return FlowOutcomes(**totals)


@dataclass(frozen=True, slots=True)
class FlowActivity:
    """What the event logs of several flows add up to."""

    flows: int
    events: int
    rounds_sent: int
    caps: int
    deliveries_asked: int
    deliveries_blocked: int
    deliveries_accepted: int
    owner_actions: int
    stages: tuple[StageTiming, ...] = ()
    """Timing per action, only for actions that have at least one timed event."""
    input_tokens: int | None = None
    output_tokens: int | None = None
    """``None`` when no event carried tokens (herdr does not report them for gates today)."""
    outcomes: FlowOutcomes = FlowOutcomes()

    def to_document(self) -> dict[str, object]:
        return {
            "flows": self.flows,
            "events": self.events,
            "rounds_sent": self.rounds_sent,
            "caps": self.caps,
            "deliveries_asked": self.deliveries_asked,
            "deliveries_blocked": self.deliveries_blocked,
            "deliveries_accepted": self.deliveries_accepted,
            "owner_actions": self.owner_actions,
            "stages": {stage.action: stage.to_document() for stage in self.stages},
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "outcomes": self.outcomes.to_document(),
        }


def _total(values: list[int | None]) -> int | None:
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def _stages(events: list[FlowEvent]) -> tuple[StageTiming, ...]:
    by_action: dict[str, list[FlowEvent]] = {}
    for event in events:
        by_action.setdefault(event.action, []).append(event)
    stages: list[StageTiming] = []
    for action in sorted(by_action):
        durations = [e.duration_ms for e in by_action[action] if e.duration_ms is not None]
        if durations:
            stages.append(
                StageTiming(
                    action, len(by_action[action]), len(durations), sum(durations), max(durations)
                )
            )
    return tuple(stages)


def summarize(logs: dict[str, list[FlowEvent]]) -> FlowActivity:
    """Counts and timings only: no flow keys, titles or text leave this function."""
    count: Counter[tuple[str, str]] = Counter()
    owner = 0
    every = [event for events in logs.values() for event in events]
    for event in every:
        count[event.action, event.result] += 1
        owner += event.actor == "owner"
    return FlowActivity(
        flows=sum(1 for events in logs.values() if events),
        events=len(every),
        rounds_sent=count["round", "sent"],
        caps=count["cap", "capped"],
        deliveries_asked=count["delivery", "asked"],
        deliveries_blocked=count["delivery", "issue"],
        deliveries_accepted=count["delivery", "accepted"] + count["accept-delivery", "accepted"],
        owner_actions=owner,
        stages=_stages(every),
        input_tokens=_total([e.input_tokens for e in every]),
        output_tokens=_total([e.output_tokens for e in every]),
        outcomes=outcomes(logs),
    )

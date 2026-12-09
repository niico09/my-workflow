"""The flow event vocabulary: closed, metadata only, tolerant when reading."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import ANY

import pytest

from herdr_kit.flow.domain.events import (
    FlowEvent,
    InvalidEventError,
    normalize_actor,
    parse_line,
    parse_log,
    summarize,
)

AT = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def event(action: str = "round", result: str = "sent", actor: str = "flow", **kw: int) -> FlowEvent:
    return FlowEvent(AT, actor, action, result, kw.get("round"))


def test_an_event_round_trips_through_its_line() -> None:
    original = event(round=2)

    assert parse_line(original.to_line()) == original


def test_an_event_line_has_only_the_metadata_keys() -> None:
    document = json.loads(event(round=1).to_line())

    assert set(document) == {"at", "actor", "action", "result", "round"}


@pytest.mark.parametrize(
    ("action", "result"), [("run-shell", "ok"), ("round", "my prompt is here"), ("", "")]
)
def test_an_event_outside_the_vocabulary_cannot_be_built(action: str, result: str) -> None:
    with pytest.raises(InvalidEventError):
        FlowEvent(AT, "flow", action, result)


def test_a_naive_time_or_absurd_round_is_refused() -> None:
    with pytest.raises(InvalidEventError):
        FlowEvent(datetime(2026, 12, 3), "flow", "round", "sent")
    with pytest.raises(InvalidEventError):
        FlowEvent(AT, "flow", "round", "sent", 10**9)


@pytest.mark.parametrize(
    "name", ["Nicolas Gomez", "token=abc123", "a" * 40, "", "x/y", "ghp_abc DEF\nmore"]
)
def test_an_actor_that_is_not_a_plain_name_is_recorded_as_other(name: str) -> None:
    assert normalize_actor(name) == "other"
    assert event(actor=name).to_line().count("other") == 1


@pytest.mark.parametrize("name", ["owner", "flow", "review", "qa-1", "dev.pi"])
def test_a_plain_actor_name_is_kept(name: str) -> None:
    assert normalize_actor(name) == name


def test_reading_skips_malformed_foreign_and_text_carrying_lines() -> None:
    good = event(round=1).to_line()
    smuggled = json.loads(good) | {"prompt": "secret diff"}
    text = "\n".join(
        [
            good,
            "not json",
            "[1, 2]",
            json.dumps({"at": "x", "actor": "a", "action": "round", "result": "sent"}),
            json.dumps(json.loads(good) | {"action": "exec"}),
            json.dumps(json.loads(good) | {"round": True}),
            json.dumps(smuggled),
            "",
        ]
    )

    parsed = parse_log(text)

    assert [e.round for e in parsed] == [1, 1]
    assert "secret" not in "".join(e.to_line() for e in parsed)


def test_the_summary_is_counts_only() -> None:
    logs = {
        "demo@a": [
            event("round", "sent", round=1),
            event("round", "sent", round=2),
            event("cap", "capped", round=2),
            event("delivery", "asked"),
            event("delivery", "issue"),
        ],
        "demo@b": [
            event("accept-delivery", "accepted", actor="owner"),
            event("delivery", "accepted"),
            event("arm", "ok", actor="owner"),
        ],
        "empty@c": [],
    }

    document = summarize(logs).to_document()

    assert document == {
        "flows": 2,
        "events": 8,
        "rounds_sent": 2,
        "caps": 1,
        "deliveries_asked": 1,
        "deliveries_blocked": 1,
        "deliveries_accepted": 2,
        "owner_actions": 2,
        "stages": {},
        "input_tokens": None,
        "output_tokens": None,
        "outcomes": ANY,
    }


def test_timed_events_round_trip_and_add_only_counts() -> None:
    timed = FlowEvent(AT, "qa", "gate", "ok", 1, duration_ms=1500, input_tokens=10, output_tokens=3)

    assert parse_line(timed.to_line()) == timed
    assert set(json.loads(timed.to_line())) == {
        "at",
        "actor",
        "action",
        "result",
        "round",
        "duration_ms",
        "input_tokens",
        "output_tokens",
    }


@pytest.mark.parametrize("field", ["duration_ms", "input_tokens", "output_tokens"])
def test_a_negative_or_absurd_count_is_refused(field: str) -> None:
    with pytest.raises(InvalidEventError):
        FlowEvent(AT, "flow", "gate", "ok", **{field: -1})
    with pytest.raises(InvalidEventError):
        FlowEvent(AT, "flow", "gate", "ok", **{field: 10**12})


@pytest.mark.parametrize("bad", ["12", True, -5, 1.5, None, 10**13])
def test_a_malformed_count_drops_the_key_not_the_line(bad: object) -> None:
    line = json.loads(event("gate", "ok").to_line()) | {"duration_ms": bad}

    parsed = parse_line(json.dumps(line))

    assert parsed is not None
    assert parsed.duration_ms is None


def test_the_summary_times_each_stage_and_totals_reported_tokens() -> None:
    logs = {
        "demo@a": [
            FlowEvent(AT, "qa", "gate", "ok", 0, duration_ms=1000, input_tokens=5),
            FlowEvent(AT, "review", "gate", "error", 0, duration_ms=3000),
            FlowEvent(AT, "flow", "review", "fail", 0, duration_ms=3200),
            FlowEvent(AT, "qa", "verdict", "pass", 0),
        ],
        "demo@b": [FlowEvent(AT, "qa", "gate", "ok", 0)],
    }

    activity = summarize(logs)

    assert activity.to_document()["stages"] == {
        "gate": {"events": 3, "timed": 2, "mean_ms": 2000, "max_ms": 3000},
        "review": {"events": 1, "timed": 1, "mean_ms": 3200, "max_ms": 3200},
    }
    assert (activity.input_tokens, activity.output_tokens) == (5, None)


def test_outcomes_count_each_flow_once_per_figure() -> None:
    def at(minute: int) -> datetime:
        return AT.replace(minute=minute)

    logs = {
        "first-pass@a": [
            FlowEvent(at(1), "qa", "gate", "ok", 0),
            FlowEvent(at(2), "flow", "review", "pass", 0),
            FlowEvent(at(3), "flow", "delivery", "asked", 0),
            FlowEvent(at(4), "flow", "delivery", "accepted", 0),
        ],
        "capped@b": [
            FlowEvent(at(1), "review", "gate", "error", 0),
            FlowEvent(at(2), "flow", "review", "fail", 0),
            FlowEvent(at(3), "flow", "round", "sent", 1),
            FlowEvent(at(4), "flow", "review", "blocked", 1),
            FlowEvent(at(5), "flow", "review", "fail", 1),
            FlowEvent(at(6), "flow", "round", "sent", 2),
            FlowEvent(at(7), "flow", "cap", "capped", 2),
        ],
        "refused@c": [
            FlowEvent(at(1), "flow", "review", "fail", 0),
            FlowEvent(at(2), "flow", "round", "sent", 1),
            FlowEvent(at(3), "flow", "review", "pass", 1),
            FlowEvent(at(4), "flow", "delivery", "issue", 1),
            FlowEvent(at(5), "owner", "accept-delivery", "accepted"),
        ],
    }

    assert summarize(logs).outcomes.to_document() == {
        "reviews": 6,
        "reviews_passed": 2,
        "reviews_blocked": 1,
        "gate_calls": 2,
        "gate_errors": 1,
        "flows_reviewed": 3,
        "flows_first_review_passed": 1,
        "flows_with_rounds": 2,
        "flows_capped": 1,
        "rounds_total": 3,
        "flows_asked_delivery": 2,
        "flows_delivered": 2,
        "flows_delivery_blocked": 1,
    }

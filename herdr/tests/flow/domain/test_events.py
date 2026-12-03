"""The flow event vocabulary: closed, metadata only, tolerant when reading."""

from __future__ import annotations

import json
from datetime import UTC, datetime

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
    }
    assert all(isinstance(value, int) for value in document.values())

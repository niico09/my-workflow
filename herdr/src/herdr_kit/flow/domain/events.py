"""The per-flow event log: who asked, what ran, how it ended.

One line per event in ``<flow state>/events.jsonl``. An event is *metadata only*: a time, an
actor name, an action from a closed list, a result from a closed list and, optionally, a
round number. There is no field that could carry a prompt, a diff, a finding or a secret,
and :func:`parse_line` drops any line (or key) that is not exactly this shape, so a hand
edited or foreign file cannot smuggle text into a report.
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
        "round",
        "cap",
        "delivery",
        "accept-delivery",
        "reset",
    }
)
RESULTS = frozenset(
    {"ok", "pass", "fail", "blocked", "sent", "error", "capped", "asked", "issue", "accepted"}
)
OTHER_ACTOR = "other"
_ACTOR = re.compile(r"[a-z0-9][a-z0-9_.-]{0,31}")
MAX_ROUND = 10_000


class InvalidEventError(ValueError):
    """An event outside the closed vocabulary."""


@dataclass(frozen=True, slots=True)
class FlowEvent:
    at: datetime
    actor: str
    action: str
    result: str
    round: int | None = None

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise InvalidEventError(f"unknown event action {self.action!r}")
        if self.result not in RESULTS:
            raise InvalidEventError(f"unknown event result {self.result!r}")
        if self.round is not None and not 0 <= self.round <= MAX_ROUND:
            raise InvalidEventError(f"round out of range: {self.round!r}")
        if self.at.tzinfo is None:
            raise InvalidEventError("event time must carry a timezone")

    def to_line(self) -> str:
        document: dict[str, str | int] = {
            "at": self.at.isoformat(timespec="seconds"),
            "actor": normalize_actor(self.actor),
            "action": self.action,
            "result": self.result,
        }
        if self.round is not None:
            document["round"] = self.round
        return json.dumps(document, separators=(",", ":"), ensure_ascii=True)


def normalize_actor(name: str) -> str:
    """An agent, gate role or ``owner``/``flow``; anything else is recorded as ``other``."""
    return name if _ACTOR.fullmatch(name) else OTHER_ACTOR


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
            datetime.fromisoformat(at), normalize_actor(actor), action, result, round_number
        )
    except ValueError:
        return None


def parse_log(text: str) -> list[FlowEvent]:
    events = (parse_line(line) for line in text.splitlines() if line.strip())
    return [event for event in events if event is not None]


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

    def to_document(self) -> dict[str, int]:
        return {
            "flows": self.flows,
            "events": self.events,
            "rounds_sent": self.rounds_sent,
            "caps": self.caps,
            "deliveries_asked": self.deliveries_asked,
            "deliveries_blocked": self.deliveries_blocked,
            "deliveries_accepted": self.deliveries_accepted,
            "owner_actions": self.owner_actions,
        }


def summarize(logs: dict[str, list[FlowEvent]]) -> FlowActivity:
    """Counts only: no flow keys, titles or text leave this function."""
    count: Counter[tuple[str, str]] = Counter()
    owner = 0
    for events in logs.values():
        for event in events:
            count[event.action, event.result] += 1
            owner += event.actor == "owner"
    return FlowActivity(
        flows=sum(1 for events in logs.values() if events),
        events=sum(len(events) for events in logs.values()),
        rounds_sent=count["round", "sent"],
        caps=count["cap", "capped"],
        deliveries_asked=count["delivery", "asked"],
        deliveries_blocked=count["delivery", "issue"],
        deliveries_accepted=count["delivery", "accepted"] + count["accept-delivery", "accepted"],
        owner_actions=owner,
    )

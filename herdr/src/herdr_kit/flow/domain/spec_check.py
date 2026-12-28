"""Acceptance criteria of a flow's task, for the spec-anchored gate brief.

Pure parsing for the opt-in gate profile key ``"spec": "required"``. ``herdr-orq plan``
writes each task's acceptance criteria into the task file as a ``## Acceptance criteria``
section of checklist items; a few hand-written tasks use a close variant of that heading
(Spanish, another heading level). The criteria are listed to the gate so it judges the
diff against the spec, and the gate reports how many are unmet or unverifiable.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?(.*\S)\s*$")
_FENCE = re.compile(r"^\s*(?:`{3}|~~~)")

_CRITERIA_HEADINGS = frozenset(
    {
        "acceptance criteria",
        "acceptance criterion",
        "acceptance",
        "criterios de aceptacion",
        "criterio de aceptacion",
        "criterios de aceptacion de la tarea",
    }
)


@dataclass(frozen=True, slots=True)
class AcceptanceCriterion:
    """One acceptance criterion, numbered from 1 in the order it appears."""

    number: int
    text: str


def parse_acceptance_criteria(task: str | None) -> tuple[AcceptanceCriterion, ...]:
    """The list items of the task's acceptance-criteria section, in order.

    Returns an empty tuple when the task is missing, has no such section, or the
    section holds no list items: the flow is then exempt from the spec check.
    Continuation lines of an item (indented, not a new item) are joined to it.
    """
    if not task:
        return ()
    items: list[str] = []
    level: int | None = None
    fenced = False
    for line in task.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        heading = _HEADING.match(line)
        if heading is not None:
            if level is not None and len(heading.group(1)) <= level:
                break
            if level is None and _is_criteria_heading(heading.group(2)):
                level = len(heading.group(1))
            continue
        if level is None:
            continue
        item = _ITEM.match(line)
        if item is not None:
            items.append(item.group(2).strip())
        elif items and line[:1].isspace() and line.strip():
            items[-1] = f"{items[-1]} {line.strip()}"
    return tuple(
        AcceptanceCriterion(number=index, text=text) for index, text in enumerate(items, start=1)
    )


def format_criteria(criteria: tuple[AcceptanceCriterion, ...]) -> str:
    """The numbered criteria, one per line, as the gate brief lists them."""
    return "\n".join(f"{criterion.number}. {criterion.text}" for criterion in criteria)


def _is_criteria_heading(text: str) -> bool:
    plain = unicodedata.normalize("NFKD", text)
    plain = "".join(char for char in plain if not unicodedata.combining(char))
    plain = re.sub(r"[^a-z0-9]+", " ", plain.lower()).strip()
    return plain in _CRITERIA_HEADINGS

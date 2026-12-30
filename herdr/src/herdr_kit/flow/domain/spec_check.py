"""Acceptance criteria of a flow's task, for the spec-anchored gate brief.

Pure parsing for the opt-in gate profile key ``"spec": "required"``. ``herdr-orq plan``
writes each task's acceptance criteria into the task file as a ``## Acceptance criteria``
section of checklist items; a few hand-written tasks use a close variant of that heading
(Spanish, another heading level). The criteria are listed to the gate so it judges the
diff against the spec, and the gate reports how many are unmet or unverifiable.
"""

from __future__ import annotations

from dataclasses import dataclass

from herdr_kit.flow.domain.task_sections import section_items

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
    items = section_items(task, _CRITERIA_HEADINGS)
    return tuple(
        AcceptanceCriterion(number=index, text=text) for index, text in enumerate(items, start=1)
    )


def format_criteria(criteria: tuple[AcceptanceCriterion, ...]) -> str:
    """The numbered criteria, one per line, as the gate brief lists them."""
    return "\n".join(f"{criterion.number}. {criterion.text}" for criterion in criteria)

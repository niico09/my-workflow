"""Acceptance criteria parsed from a flow's task file, for the spec-anchored gate."""

from __future__ import annotations

import pytest

from herdr_kit.flow.domain.spec_check import (
    AcceptanceCriterion,
    format_criteria,
    parse_acceptance_criteria,
)


def test_checklist_items_of_the_acceptance_section_are_numbered_in_order() -> None:
    task = (
        "# Task t1\n\n## Contexto\n\n- not a criterion\n\n"
        "## Acceptance criteria\n\n"
        "- [ ] the builder emits 5 body parameters\n"
        "- [x] missing values raise a specific error\n"
        "- [ ] lint and tests pass\n\n"
        "## Checks\n\n- not a criterion either\n"
    )

    assert parse_acceptance_criteria(task) == (
        AcceptanceCriterion(1, "the builder emits 5 body parameters"),
        AcceptanceCriterion(2, "missing values raise a specific error"),
        AcceptanceCriterion(3, "lint and tests pass"),
    )


@pytest.mark.parametrize(
    "heading",
    [
        "## Acceptance criteria",
        "### Acceptance Criteria:",
        "# Acceptance",
        "## Criterios de aceptación",
        "## Criterios de aceptacion",
        "## **Acceptance criteria**",
    ],
)
def test_heading_variants_are_recognised(heading: str) -> None:
    task = f"{heading}\n\n1. first\n2) second\n* third\n"

    assert [c.text for c in parse_acceptance_criteria(task)] == ["first", "second", "third"]


def test_continuation_lines_join_their_item_and_subsections_stay_inside() -> None:
    task = (
        "## Acceptance criteria\n\n"
        "- the export writes one row\n"
        "  per user, sorted by id\n"
        "### Edge cases\n"
        "- an empty input writes only the header\n\n"
        "## Pasos\n\n- step\n"
    )

    assert [c.text for c in parse_acceptance_criteria(task)] == [
        "the export writes one row per user, sorted by id",
        "an empty input writes only the header",
    ]


def test_list_markers_inside_a_code_fence_are_not_criteria() -> None:
    fence = "\x60" * 3
    task = (
        f"## Acceptance criteria\n\n- real\n\n{fence}\n- sample output\n## not a heading\n{fence}\n"
    )

    assert [c.text for c in parse_acceptance_criteria(task)] == ["real"]


@pytest.mark.parametrize(
    "task",
    [
        None,
        "",
        "# Task\n\n## Pasos\n\n- do it\n",
        "## Acceptance criteria\n\nNo list here, only prose.\n",
    ],
)
def test_a_task_without_criteria_is_exempt(task: str | None) -> None:
    assert parse_acceptance_criteria(task) == ()


def test_format_criteria_numbers_each_line() -> None:
    criteria = (AcceptanceCriterion(1, "a"), AcceptanceCriterion(2, "b"))

    assert format_criteria(criteria) == "1. a\n2. b"

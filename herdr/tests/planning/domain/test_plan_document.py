"""Plan <-> plan.json document round trip."""

from __future__ import annotations

import pytest
from support.planning_fixtures import plan, task

from herdr_kit.planning.domain.plan import Plan, PlanFormatError


def test_a_plan_survives_a_document_round_trip() -> None:
    original = plan(
        task("api", touches=("functions",)),
        task("screen", "acme-fe", depends_on=("api",)),
        contract="GET /x",
    )

    assert Plan.from_document(original.to_document()) == original


def test_a_foreign_document_is_rejected() -> None:
    with pytest.raises(PlanFormatError):
        Plan.from_document({"schema_version": 99})


def test_task_lookup_by_id() -> None:
    candidate = plan(task("a"), task("b"))

    assert candidate.task("b") == task("b")
    assert candidate.task("zzz") is None

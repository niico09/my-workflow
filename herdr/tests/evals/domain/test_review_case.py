"""Review cases: strict JSONL, unique ids, and labels the owner confirms."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from herdr_kit.evals.domain.review_case import (
    PUBLIC_SOURCES,
    CaseFormatError,
    dump_cases,
    parse_cases,
    relabel,
)

FIXTURES = Path(__file__).parents[3] / "evals" / "fixtures" / "reviews.jsonl"


def a_case(**changes: object) -> dict[str, object]:
    document: dict[str, object] = {
        "schema_version": 1,
        "id": "case-1",
        "role": "qa",
        "skill": "review-correctness",
        "source": "synthetic",
        "split": "work",
        "input": {"diff_stat": "1 file", "diff_excerpt": "+x"},
        "review": {"verdict": "pass", "findings": []},
        "label": {"verdict": "fail", "why": "missed a bug", "label_status": "provisional"},
    }
    return document | changes


def test_a_case_round_trips_through_its_line() -> None:
    (case,) = parse_cases(json.dumps(a_case()))

    assert parse_cases(dump_cases([case])) == [case]
    assert not case.recorded_matches_label


@pytest.mark.parametrize(
    "bad",
    [
        a_case(id="Has Spaces"),
        a_case(source="client"),
        a_case(extra="field"),
        a_case(label={"verdict": "fail", "why": "", "label_status": "provisional"}),
        a_case(label={"verdict": "maybe", "why": "x", "label_status": "provisional"}),
    ],
)
def test_an_invalid_case_names_its_line(bad: dict[str, object]) -> None:
    with pytest.raises(CaseFormatError, match="line 2"):
        parse_cases("\n".join([json.dumps(a_case(id="ok")), json.dumps(bad)]))


def test_duplicate_ids_are_refused() -> None:
    with pytest.raises(CaseFormatError, match="duplicate"):
        parse_cases("\n".join([json.dumps(a_case())] * 2))


def test_relabel_confirms_and_keeps_the_drafted_reason_unless_given() -> None:
    (case,) = parse_cases(json.dumps(a_case()))

    kept = relabel(case, "pass")
    replaced = relabel(case, "fail", "my reason", {"q1": "fail"})

    assert (kept.label.verdict, kept.label.why, kept.label.label_status) == (
        "pass",
        "missed a bug",
        "confirmed",
    )
    assert (replaced.label.why, replaced.label.notes) == ("my reason", {"q1": "fail"})


def test_the_committed_fixtures_are_public_and_provisional() -> None:
    cases = parse_cases(FIXTURES.read_text(encoding="utf-8"))

    assert len(cases) >= 4
    assert {case.source for case in cases} <= PUBLIC_SOURCES
    assert {case.split for case in cases} == {"work", "holdout"}
    assert all(case.label.label_status == "provisional" for case in cases)

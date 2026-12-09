"""Only the chosen case changes when the owner confirms a label."""

from __future__ import annotations

import json

import pytest

from herdr_kit.evals.application.labels import LabelCases, UnknownCaseError
from herdr_kit.evals.domain.review_case import ReviewCase, parse_cases


class MemoryStore:
    def __init__(self, cases: list[ReviewCase]) -> None:
        self.cases = cases
        self.saves = 0

    def load(self) -> list[ReviewCase]:
        return list(self.cases)

    def save(self, cases: list[ReviewCase]) -> None:
        self.cases = cases
        self.saves += 1


def cases(*ids: str) -> list[ReviewCase]:
    lines = [
        json.dumps(
            {
                "schema_version": 1,
                "id": case_id,
                "role": "qa",
                "skill": "review-correctness",
                "source": "synthetic",
                "split": "work",
                "input": {"diff_stat": "", "diff_excerpt": ""},
                "review": {"verdict": "pass"},
                "label": {"verdict": "fail", "why": "w", "label_status": "provisional"},
            }
        )
        for case_id in ids
    ]
    return parse_cases("\n".join(lines))


def test_confirming_one_case_leaves_the_others_untouched() -> None:
    store = MemoryStore(cases("a", "b"))

    LabelCases(store).confirm("b", "pass", "right after all")

    assert [c.label.label_status for c in store.cases] == ["provisional", "confirmed"]
    assert store.cases[1].label.verdict == "pass"
    assert store.saves == 1


def test_an_unknown_case_changes_nothing() -> None:
    store = MemoryStore(cases("a"))

    with pytest.raises(UnknownCaseError):
        LabelCases(store).confirm("zzz", "pass")
    assert store.saves == 0

"""The eval runner judges each case of the split ``runs`` times and keeps the failures."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from review_case_builder import make_case

from herdr_kit.evals.application.ports import JudgeError
from herdr_kit.evals.application.run_review_eval import RunReviewEval
from herdr_kit.evals.domain.judge import JudgeVerdict

if TYPE_CHECKING:
    from collections.abc import Sequence

    from herdr_kit.evals.domain.judge import JudgeQuestion
    from herdr_kit.evals.domain.review_case import ReviewCase


class FakeJudge:
    name = "fake"
    model = "m"

    def __init__(self, fail_on: int | None = None) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.fail_on = fail_on

    def judge(
        self, case: ReviewCase, skill: str | None, questions: Sequence[JudgeQuestion]
    ) -> JudgeVerdict:
        self.calls.append((case.id, skill))
        if len(self.calls) == self.fail_on:
            raise JudgeError("boom")
        return JudgeVerdict({q.id: "pass" for q in questions}, duration_ms=5)


CASES = [make_case("w1"), make_case("h1", split="holdout"), make_case("w2")]


def test_default_split_keeps_the_holdout_unseen() -> None:
    judge = FakeJudge()
    report = RunReviewEval(judge, runs=3, skills=lambda s: f"text of {s}").run(CASES)
    assert [r.case.id for r in report.results] == ["w1", "w2"]
    assert len(judge.calls) == 6
    assert judge.calls[0] == ("w1", "text of review-correctness")


def test_a_failed_run_is_counted_not_fatal() -> None:
    report = RunReviewEval(FakeJudge(fail_on=2), runs=3).run(CASES, split="holdout")
    (result,) = report.results
    assert len(result.runs) == 2
    assert result.errors == ("boom",)


def test_without_a_judge_only_the_label_scores_exist() -> None:
    report = RunReviewEval(None).run(CASES, split="all")
    assert report.judge is None
    assert report.runs_per_case == 0
    assert all(not r.runs for r in report.results)


@pytest.mark.parametrize(("runs", "split"), [(0, "work"), (1, "test")])
def test_bad_parameters_are_refused(runs: int, split: str) -> None:
    with pytest.raises(ValueError, match=r"runs|split"):
        RunReviewEval(FakeJudge(), runs=runs).run(CASES, split=split)

"""Deterministic A/B comparison between two review-skill eval reports."""

from __future__ import annotations

from herdr_kit.evals.domain.ab_compare import compare_ab, format_ab_summary
from herdr_kit.evals.domain.judge import QUESTIONS, JudgeVerdict
from herdr_kit.evals.domain.review_case import (
    Label,
    RecordedReview,
    ReviewCase,
    ReviewInput,
    Verdict,
)
from herdr_kit.evals.domain.scoring import CaseResult, EvalReport


def _case(case_id: str, verdict: Verdict = "pass", expected: Verdict = "pass") -> ReviewCase:
    return ReviewCase(
        schema_version=1,
        source="synthetic",
        id=case_id,
        role="review",
        skill="review-correctness",
        split="work",
        input=ReviewInput(diff_stat="1 file", diff_excerpt="+x = 1"),
        review=RecordedReview(verdict=verdict, findings=()),
        label=Label(verdict=expected, why="test", label_status="confirmed"),
    )


def _verdict(passed: bool) -> JudgeVerdict:
    val: Verdict = "pass" if passed else "fail"
    return JudgeVerdict(
        answers={q.id: val for q in QUESTIONS},
        duration_ms=10,
    )


def test_compare_ab_tracks_improved_regressed_and_deltas() -> None:
    c1 = _case("c1", verdict="pass", expected="pass")
    c2 = _case("c2", verdict="pass", expected="pass")
    c3 = _case("c3", verdict="pass", expected="pass")

    base = EvalReport(
        judge="fake",
        model="m",
        split="work",
        runs_per_case=1,
        questions=QUESTIONS,
        results=(
            CaseResult(c1, (_verdict(False),)),
            CaseResult(c2, (_verdict(True),)),
            CaseResult(c3, (_verdict(True),)),
        ),
    )
    cand = EvalReport(
        judge="fake",
        model="m",
        split="work",
        runs_per_case=1,
        questions=QUESTIONS,
        results=(
            CaseResult(c1, (_verdict(True),)),
            CaseResult(c2, (_verdict(False),)),
            CaseResult(c3, (_verdict(True),)),
        ),
    )

    comp = compare_ab(base, cand, baseline_label="v1", candidate_label="v2")
    assert comp.improved == 1
    assert comp.regressed == 1
    assert comp.unchanged == 1
    assert comp.judge_vs_label_delta == 0.0
    summary = format_ab_summary(comp)
    assert "v1 vs v2" in summary
    assert "+1 improved, -1 regressed" in summary

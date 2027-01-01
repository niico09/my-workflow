"""Unit tests for root-cause scoring, A/B split breakdown and LangSmith evaluators."""

from __future__ import annotations

from herdr_kit.evals.domain.ab_compare import compare_ab, format_ab_summary
from herdr_kit.evals.domain.judge import QUESTIONS, JudgeVerdict
from herdr_kit.evals.domain.review_case import (
    Label,
    LineSpan,
    RecordedReview,
    ReviewCase,
    ReviewInput,
    RootCause,
    Split,
    Verdict,
)
from herdr_kit.evals.domain.root_cause_scoring import parse_finding, score_root_causes
from herdr_kit.evals.domain.scoring import CaseResult, EvalReport


def _make_case(  # noqa: PLR0913
    case_id: str,
    *,
    split: Split = "work",
    label_verdict: Verdict = "fail",
    findings: tuple[str, ...] = (),
    root_causes: tuple[RootCause, ...] = (),
    tags: tuple[str, ...] = (),
) -> ReviewCase:
    return ReviewCase(
        schema_version=1,
        id=case_id,
        role="review",
        skill="review-correctness",
        source="synthetic",
        split=split,
        tags=tags,
        root_causes=root_causes,
        input=ReviewInput(diff_stat="1 file", diff_excerpt="+x = 1"),
        review=RecordedReview(verdict="fail" if findings else "pass", findings=findings),
        label=Label(verdict=label_verdict, why="reason", label_status="confirmed"),
    )


def _verdict(
    passed: bool = True,
    *,
    diagnosis: bool | None = None,
    fix_valid: bool | None = None,
    findings: tuple[str, ...] = (),
) -> JudgeVerdict:
    ans: Verdict = "pass" if passed else "fail"
    return JudgeVerdict(
        answers={q.id: ans for q in QUESTIONS},
        duration_ms=10,
        diagnosis_correct=diagnosis,
        suggested_fix_valid=fix_valid,
        findings=findings,
    )


def test_parse_finding_handles_colon_and_paren_formats() -> None:
    f1 = parse_finding("src/app/loan.ts:42-45 missing null check")
    assert f1.file == "src/app/loan.ts"
    assert f1.start_line == 42
    assert f1.end_line == 45

    f2 = parse_finding("Bug in a/src/calc.py (line 18): division by zero")
    assert f2.file == "src/calc.py"
    assert f2.start_line == 18
    assert f2.end_line == 18


def test_same_root_cause_across_five_findings_counts_once() -> None:
    rc = RootCause(
        id="rc-1",
        summary="null dereference propagated across handlers",
        spans=(
            LineSpan(file="src/a.py", start_line=10, end_line=12),
            LineSpan(file="src/b.py", start_line=20, end_line=22),
            LineSpan(file="src/c.py", start_line=30, end_line=32),
            LineSpan(file="src/d.py", start_line=40, end_line=42),
            LineSpan(file="src/e.py", start_line=50, end_line=52),
        ),
    )
    case = _make_case(
        "bug-1",
        root_causes=(rc,),
        findings=(
            "src/a.py:11 null deref",
            "src/b.py:21 null deref",
            "src/c.py:31 null deref",
            "src/d.py:41 null deref",
            "src/e.py:51 null deref",
        ),
    )
    metrics = score_root_causes([CaseResult(case)])
    assert metrics.recall.count == 1
    assert metrics.recall.of == 1
    assert metrics.precision.count == 1
    assert metrics.precision.of == 1
    assert metrics.case_scores[0].false_positive_groups == ()


def test_repeated_noise_groups_together_and_clean_pr_tracks_fp_rate() -> None:
    clean1 = _make_case(
        "clean-1",
        label_verdict="pass",
        tags=("clean-pr",),
        findings=(
            "src/foo.py:10 consider renaming variable",
            "src/foo.py:12 consider renaming variable",
            "src/other.py:99 unused import style",
        ),
    )
    clean2 = _make_case("clean-2", label_verdict="pass", tags=("clean-pr",), findings=())
    metrics = score_root_causes([CaseResult(clean1), CaseResult(clean2)])
    assert metrics.clean_cases == 2
    # First two findings collapse into one region group; third is a second group.
    assert metrics.clean_pr_fp_groups == 2
    assert metrics.clean_prs_with_fp == 1
    assert metrics.fp_per_clean_pr == 1.0


def test_diagnosis_and_suggested_fix_tracked_separately_and_ab_splits() -> None:
    rc = RootCause(
        id="rc-1",
        summary="off-by-one",
        spans=(LineSpan(file="src/calc.py", start_line=10, end_line=15),),
    )
    c_work = _make_case("bug-work", split="work", root_causes=(rc,))
    c_hold = _make_case("clean-hold", split="holdout", label_verdict="pass", tags=("clean-pr",))

    base_report = EvalReport(
        judge="fake",
        model="m1",
        split="all",
        runs_per_case=1,
        results=(
            CaseResult(c_work, (_verdict(False, diagnosis=True, fix_valid=False),)),
            CaseResult(
                c_hold,
                (_verdict(False, findings=("src/unrelated.py:5 nit",)),),
            ),
        ),
        questions=QUESTIONS,
    )
    cand_report = EvalReport(
        judge="fake",
        model="m1",
        split="all",
        runs_per_case=1,
        results=(
            CaseResult(
                c_work,
                (
                    _verdict(
                        True,
                        diagnosis=True,
                        fix_valid=True,
                        findings=("src/calc.py:12 off-by-one",),
                    ),
                ),
            ),
            CaseResult(c_hold, (_verdict(True),)),
        ),
        questions=QUESTIONS,
    )

    comp = compare_ab(base_report, cand_report)
    assert comp.root_cause_recall_delta == 1.0
    assert comp.diagnosis_correct_delta == 0.0
    assert comp.suggested_fix_valid_delta == 1.0
    assert set(comp.by_split.keys()) == {"work", "holdout"}
    assert comp.by_split["holdout"].baseline_root_cause.fp_per_clean_pr == 1.0
    assert comp.by_split["holdout"].candidate_root_cause.fp_per_clean_pr == 0.0
    summary = format_ab_summary(comp)
    assert "root-cause rec" in summary
    assert "diagnosis ok" in summary
    assert "fix valid" in summary
    assert "by split:" in summary

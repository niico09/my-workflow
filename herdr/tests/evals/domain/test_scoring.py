"""The eval report counts what it claims, with honest denominators."""

from __future__ import annotations

from review_case_builder import make_case

from herdr_kit.evals.domain.judge import QUESTIONS, JudgeVerdict
from herdr_kit.evals.domain.scoring import CaseResult, EvalReport, Ratio

IDS = [q.id for q in QUESTIONS]


def verdict(*, passed: bool = True, ms: int = 1000, **usage: float) -> JudgeVerdict:
    answers = dict.fromkeys(IDS, "pass")
    if not passed:
        answers[IDS[0]] = "fail"
    return JudgeVerdict(
        answers=answers,  # type: ignore[arg-type]
        duration_ms=ms,
        input_tokens=int(usage["tin"]) if "tin" in usage else None,
        output_tokens=int(usage["tout"]) if "tout" in usage else None,
        cost_usd=usage.get("cost"),
    )


def report(*results: CaseResult) -> EvalReport:
    return EvalReport("fake", "m", "work", 3, tuple(results), QUESTIONS)


def test_ratio_without_denominator_is_not_a_zero() -> None:
    assert Ratio(0, 0).rate is None
    assert Ratio(0, 0).text() == "n/d"
    assert Ratio(1, 4).text() == "1/4 (25%)"


def test_gate_scores_split_missed_defects_from_false_alarms() -> None:
    result = report(
        CaseResult(make_case("missed", gate="pass", label="fail")),
        CaseResult(make_case("alarm", gate="fail", label="pass", status="confirmed")),
        CaseResult(make_case("right", gate="fail", label="fail", reverted=False)),
    )
    assert result.gate_agreement() == Ratio(1, 3)
    assert result.gate_agreement(confirmed_only=True) == Ratio(0, 1)
    assert result.missed_defects == Ratio(1, 2)
    assert result.false_alarms == Ratio(1, 1)
    assert result.reverted_after_pass == Ratio(0, 1)


def test_a_reverted_diff_the_gate_passed_counts_against_the_gate() -> None:
    result = report(CaseResult(make_case(gate="pass", label="fail", reverted=True)))
    assert result.reverted_after_pass == Ratio(1, 1)


def test_judge_scores_majority_consistency_and_usage() -> None:
    wrong_gate = make_case("wrong", gate="pass", label="fail")
    right_gate = make_case("right", gate="fail", label="fail")
    result = report(
        CaseResult(wrong_gate, (verdict(passed=False), verdict(passed=False), verdict())),
        CaseResult(
            right_gate,
            (verdict(ms=2000, tin=10, tout=2, cost=0.5), verdict(ms=4000, tin=5, tout=1)),
            errors=("timeout",),
        ),
    )
    assert result.judge_vs_label == Ratio(2, 2)
    assert result.consistency == Ratio(1, 2)
    assert result.judge_runs == Ratio(5, 6)
    assert result.question_pass(IDS[0]) == Ratio(3, 5)
    assert result.question_pass(IDS[1]) == Ratio(5, 5)
    assert result.mean_duration_ms == 1800
    assert result.usage() == {"input_tokens": 15, "output_tokens": 3, "cost_usd": 0.5}


def test_usage_not_reported_stays_unknown() -> None:
    result = report(CaseResult(make_case(), (verdict(),)))
    assert result.usage() == {"input_tokens": None, "output_tokens": None, "cost_usd": None}


def test_calibration_compares_the_majority_answer_with_the_owner_notes() -> None:
    case = make_case(notes={IDS[0]: "fail", IDS[1]: "fail"})
    result = report(CaseResult(case, (verdict(passed=False), verdict(passed=False), verdict())))
    assert result.calibration == Ratio(1, 2)
    assert report(CaseResult(make_case(), (verdict(),))).calibration == Ratio(0, 0)


def test_document_carries_no_diff_or_finding_text() -> None:
    case = make_case(findings=["secret finding text"])
    document = report(CaseResult(case, (verdict(),))).to_document()
    assert "secret finding text" not in repr(document)
    assert document["labels"] == {"provisional": 1, "confirmed": 0}

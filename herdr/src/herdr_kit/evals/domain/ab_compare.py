"""Deterministic A/B comparison between two review-skill eval runs (baseline vs candidate)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from herdr_kit.evals.domain.root_cause_scoring import RootCauseMetrics, score_root_causes

if TYPE_CHECKING:
    from herdr_kit.evals.domain.scoring import CaseResult, EvalReport, Ratio

type CaseOutcome = Literal["improved", "regressed", "unchanged", "unknown"]


@dataclass(frozen=True, slots=True)
class CaseDelta:
    case_id: str
    skill: str
    baseline_matches_label: bool | None
    candidate_matches_label: bool | None
    outcome: CaseOutcome

    def to_document(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "skill": self.skill,
            "baseline_matches_label": self.baseline_matches_label,
            "candidate_matches_label": self.candidate_matches_label,
            "outcome": self.outcome,
        }


@dataclass(frozen=True, slots=True)
class SplitABSummary:
    split: str
    cases: int
    baseline_judge_vs_label: Ratio
    candidate_judge_vs_label: Ratio
    baseline_root_cause: RootCauseMetrics
    candidate_root_cause: RootCauseMetrics

    def to_document(self) -> dict[str, object]:
        return {
            "split": self.split,
            "cases": self.cases,
            "baseline_judge_vs_label": self.baseline_judge_vs_label.to_document(),
            "candidate_judge_vs_label": self.candidate_judge_vs_label.to_document(),
            "baseline_root_cause": self.baseline_root_cause.to_document(),
            "candidate_root_cause": self.candidate_root_cause.to_document(),
        }


def _rate_delta(base_rate: float | None, cand_rate: float | None) -> float | None:
    if base_rate is None or cand_rate is None:
        return None
    return round(cand_rate - base_rate, 4)


@dataclass(frozen=True, slots=True)
class ABComparison:
    baseline_label: str
    candidate_label: str
    baseline: EvalReport
    candidate: EvalReport
    case_deltas: tuple[CaseDelta, ...]
    by_split: dict[str, SplitABSummary]

    @property
    def improved(self) -> int:
        return sum(d.outcome == "improved" for d in self.case_deltas)

    @property
    def regressed(self) -> int:
        return sum(d.outcome == "regressed" for d in self.case_deltas)

    @property
    def unchanged(self) -> int:
        return sum(d.outcome == "unchanged" for d in self.case_deltas)

    @property
    def judge_vs_label_delta(self) -> float | None:
        return _rate_delta(self.baseline.judge_vs_label.rate, self.candidate.judge_vs_label.rate)

    @property
    def calibration_delta(self) -> float | None:
        return _rate_delta(self.baseline.calibration.rate, self.candidate.calibration.rate)

    @property
    def root_cause_recall_delta(self) -> float | None:
        return _rate_delta(
            self.baseline.root_cause_metrics.recall.rate,
            self.candidate.root_cause_metrics.recall.rate,
        )

    @property
    def root_cause_precision_delta(self) -> float | None:
        return _rate_delta(
            self.baseline.root_cause_metrics.precision.rate,
            self.candidate.root_cause_metrics.precision.rate,
        )

    @property
    def diagnosis_correct_delta(self) -> float | None:
        return _rate_delta(
            self.baseline.root_cause_metrics.diagnosis_correct.rate,
            self.candidate.root_cause_metrics.diagnosis_correct.rate,
        )

    @property
    def suggested_fix_valid_delta(self) -> float | None:
        return _rate_delta(
            self.baseline.root_cause_metrics.suggested_fix_valid.rate,
            self.candidate.root_cause_metrics.suggested_fix_valid.rate,
        )

    def question_deltas(self) -> dict[str, float | None]:
        deltas: dict[str, float | None] = {}
        for question in self.baseline.questions:
            base_rate = self.baseline.question_pass(question.id).rate
            cand_rate = self.candidate.question_pass(question.id).rate
            deltas[question.id] = _rate_delta(base_rate, cand_rate)
        return deltas

    def to_document(self) -> dict[str, object]:
        return {
            "baseline_label": self.baseline_label,
            "candidate_label": self.candidate_label,
            "cases": len(self.case_deltas),
            "improved": self.improved,
            "regressed": self.regressed,
            "unchanged": self.unchanged,
            "judge_vs_label_delta": self.judge_vs_label_delta,
            "calibration_delta": self.calibration_delta,
            "root_cause_recall_delta": self.root_cause_recall_delta,
            "root_cause_precision_delta": self.root_cause_precision_delta,
            "diagnosis_correct_delta": self.diagnosis_correct_delta,
            "suggested_fix_valid_delta": self.suggested_fix_valid_delta,
            "question_deltas": self.question_deltas(),
            "by_split": {k: v.to_document() for k, v in self.by_split.items()},
            "case_deltas": [d.to_document() for d in self.case_deltas],
            "baseline": self.baseline.to_document(),
            "candidate": self.candidate.to_document(),
        }


def _matches_label(result: CaseResult | None) -> bool | None:
    if result is None:
        return None
    live = result.majority_live_verdict
    if live is not None:
        return live == result.case.label.verdict
    if result.majority_passed is None:
        return None
    return result.majority_passed == result.case.recorded_matches_label


def _judge_vs_label_ratio(results: list[CaseResult]) -> Ratio:
    from herdr_kit.evals.domain.scoring import Ratio  # noqa: PLC0415

    scored = [ok for r in results if (ok := _matches_label(r)) is not None]
    return Ratio(sum(scored), len(scored))


def compare_ab(
    baseline: EvalReport,
    candidate: EvalReport,
    *,
    baseline_label: str = "baseline",
    candidate_label: str = "candidate",
) -> ABComparison:
    """Compare ``baseline`` and ``candidate`` eval reports case by case and by split."""
    cand_by_id = {result.case.id: result for result in candidate.results}
    deltas: list[CaseDelta] = []
    splits_seen: list[str] = []
    for base_res in baseline.results:
        if base_res.case.split not in splits_seen:
            splits_seen.append(base_res.case.split)
        cand_res = cand_by_id.get(base_res.case.id)
        base_ok = _matches_label(base_res)
        cand_ok = _matches_label(cand_res)
        outcome: CaseOutcome
        if base_ok is None or cand_ok is None:
            outcome = "unknown"
        elif not base_ok and cand_ok:
            outcome = "improved"
        elif base_ok and not cand_ok:
            outcome = "regressed"
        else:
            outcome = "unchanged"
        deltas.append(
            CaseDelta(
                case_id=base_res.case.id,
                skill=base_res.case.skill,
                baseline_matches_label=base_ok,
                candidate_matches_label=cand_ok,
                outcome=outcome,
            )
        )

    by_split: dict[str, SplitABSummary] = {}
    for split_name in splits_seen:
        b_res = [r for r in baseline.results if r.case.split == split_name]
        c_res = [r for r in candidate.results if r.case.split == split_name]
        by_split[split_name] = SplitABSummary(
            split=split_name,
            cases=len(b_res),
            baseline_judge_vs_label=_judge_vs_label_ratio(b_res),
            candidate_judge_vs_label=_judge_vs_label_ratio(c_res),
            baseline_root_cause=score_root_causes(b_res),
            candidate_root_cause=score_root_causes(c_res),
        )

    return ABComparison(
        baseline_label=baseline_label,
        candidate_label=candidate_label,
        baseline=baseline,
        candidate=candidate,
        case_deltas=tuple(deltas),
        by_split=by_split,
    )


def _fmt_fp(value: float | None) -> str:
    return "n/d" if value is None else f"{value:.2f}"


def _fmt_delta(value: float | None) -> str:
    return "n/d" if value is None else f"{value:+.1%}"


def format_ab_summary(comparison: ABComparison) -> str:
    """Human-readable summary of an A/B review-skill evaluation."""
    lines = [
        f"A/B review eval: {comparison.baseline_label} vs {comparison.candidate_label} "
        f"({len(comparison.case_deltas)} cases)",
        (
            f"  live verdict   : {comparison.baseline.live_verdict_accuracy.text()} -> "
            f"{comparison.candidate.live_verdict_accuracy.text()}"
            if (
                comparison.baseline.live_verdict_accuracy.of
                or comparison.candidate.live_verdict_accuracy.of
            )
            else f"  judge vs label : {comparison.baseline.judge_vs_label.text()} -> "
            f"{comparison.candidate.judge_vs_label.text()} "
            f"({_fmt_delta(comparison.judge_vs_label_delta)})"
        ),
        f"  case outcomes  : +{comparison.improved} improved, -{comparison.regressed} regressed, "
        f"={comparison.unchanged} unchanged",
    ]
    base_rc = comparison.baseline.root_cause_metrics
    cand_rc = comparison.candidate.root_cause_metrics
    has_rc = (
        base_rc.bug_cases
        or base_rc.clean_cases
        or base_rc.diagnosis_correct.of
        or base_rc.suggested_fix_valid.of
    )
    if comparison.baseline.errored_cases or comparison.candidate.errored_cases:
        lines.append(
            f"  errors/timeout : base={comparison.baseline.errored_cases} "
            f"(timeouts={comparison.baseline.timed_out_cases}), "
            f"cand={comparison.candidate.errored_cases} "
            f"(timeouts={comparison.candidate.timed_out_cases})"
        )
    if has_rc:
        lines += [
            f"  root-cause rec : {base_rc.recall.text()} -> {cand_rc.recall.text()} "
            f"({_fmt_delta(comparison.root_cause_recall_delta)})",
            f"  root-cause prec: {base_rc.precision.text()} -> {cand_rc.precision.text()} "
            f"({_fmt_delta(comparison.root_cause_precision_delta)})",
            f"  FP / clean PR  : {_fmt_fp(base_rc.fp_per_clean_pr)} -> "
            f"{_fmt_fp(cand_rc.fp_per_clean_pr)} "
            f"(clean PRs: {base_rc.clean_cases})",
        ]
        lines.append(
            f"  diagnosis ok   : {base_rc.diagnosis_correct.text()} -> "
            f"{cand_rc.diagnosis_correct.text()} "
            f"({_fmt_delta(comparison.diagnosis_correct_delta)})"
        )
        lines.append(
            f"  fix valid      : {base_rc.suggested_fix_valid.text()} -> "
            f"{cand_rc.suggested_fix_valid.text()} "
            f"({_fmt_delta(comparison.suggested_fix_valid_delta)})"
        )
    if len(comparison.by_split) > 1:
        lines.append("  by split:")
        for split_name, summary in comparison.by_split.items():
            lines.append(
                f"    {split_name:<8} ({summary.cases} cases): "
                f"judge {summary.baseline_judge_vs_label.text()} -> "
                f"{summary.candidate_judge_vs_label.text()}, "
                f"rc-recall {summary.baseline_root_cause.recall.text()} -> "
                f"{summary.candidate_root_cause.recall.text()}, "
                f"FP/clean {_fmt_fp(summary.baseline_root_cause.fp_per_clean_pr)} -> "
                f"{_fmt_fp(summary.candidate_root_cause.fp_per_clean_pr)}"
            )
    q_deltas = comparison.question_deltas()
    if any(v is not None for v in q_deltas.values()):
        lines.append("  question pass deltas:")
        for q_id, q_delta in q_deltas.items():
            lines.append(f"    {q_id}: {_fmt_delta(q_delta)}")
    return "\n".join(lines)

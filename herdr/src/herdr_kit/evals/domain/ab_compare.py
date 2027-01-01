"""Deterministic A/B comparison between two review-skill eval runs (baseline vs candidate)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from herdr_kit.evals.domain.scoring import CaseResult, EvalReport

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
class ABComparison:
    baseline_label: str
    candidate_label: str
    baseline: EvalReport
    candidate: EvalReport
    case_deltas: tuple[CaseDelta, ...]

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
        base_rate = self.baseline.judge_vs_label.rate
        cand_rate = self.candidate.judge_vs_label.rate
        if base_rate is None or cand_rate is None:
            return None
        return round(cand_rate - base_rate, 4)

    @property
    def calibration_delta(self) -> float | None:
        base_rate = self.baseline.calibration.rate
        cand_rate = self.candidate.calibration.rate
        if base_rate is None or cand_rate is None:
            return None
        return round(cand_rate - base_rate, 4)

    def question_deltas(self) -> dict[str, float | None]:
        deltas: dict[str, float | None] = {}
        for question in self.baseline.questions:
            base_rate = self.baseline.question_pass(question.id).rate
            cand_rate = self.candidate.question_pass(question.id).rate
            deltas[question.id] = (
                None if base_rate is None or cand_rate is None else round(cand_rate - base_rate, 4)
            )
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
            "question_deltas": self.question_deltas(),
            "case_deltas": [d.to_document() for d in self.case_deltas],
            "baseline": self.baseline.to_document(),
            "candidate": self.candidate.to_document(),
        }


def _matches_label(result: CaseResult | None) -> bool | None:
    if result is None or result.majority_passed is None:
        return None
    return result.majority_passed == result.case.recorded_matches_label


def compare_ab(
    baseline: EvalReport,
    candidate: EvalReport,
    *,
    baseline_label: str = "baseline",
    candidate_label: str = "candidate",
) -> ABComparison:
    """Compare ``baseline`` and ``candidate`` eval reports case by case."""
    cand_by_id = {result.case.id: result for result in candidate.results}
    deltas: list[CaseDelta] = []
    for base_res in baseline.results:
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
    return ABComparison(
        baseline_label=baseline_label,
        candidate_label=candidate_label,
        baseline=baseline,
        candidate=candidate,
        case_deltas=tuple(deltas),
    )


def format_ab_summary(comparison: ABComparison) -> str:
    """Human-readable summary of an A/B review-skill evaluation."""
    delta = comparison.judge_vs_label_delta
    delta_txt = "n/d" if delta is None else f"{delta:+.1%}"
    lines = [
        f"A/B review eval: {comparison.baseline_label} vs {comparison.candidate_label} "
        f"({len(comparison.case_deltas)} cases)",
        f"  judge vs label : {comparison.baseline.judge_vs_label.text()} -> "
        f"{comparison.candidate.judge_vs_label.text()} ({delta_txt})",
        f"  case outcomes  : +{comparison.improved} improved, -{comparison.regressed} regressed, "
        f"={comparison.unchanged} unchanged",
    ]
    q_deltas = comparison.question_deltas()
    if any(v is not None for v in q_deltas.values()):
        lines.append("  question pass deltas:")
        for q_id, q_delta in q_deltas.items():
            q_txt = "n/d" if q_delta is None else f"{q_delta:+.1%}"
            lines.append(f"    {q_id}: {q_txt}")
    return "\n".join(lines)

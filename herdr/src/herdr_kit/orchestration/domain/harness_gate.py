"""Whether a candidate harness may replace the baseline, judged on past runs.

Pure decision for ``herdr-orq gate`` over a :class:`FailureReport`: every failure rate the
report keeps (planning failed, first review failed, capped, verification failed) is lower
when better. The verdict, in order:

* ``insufficient``: either harness has fewer than ``min_runs`` runs;
* ``reject``: the candidate's rate is higher on at least one comparable metric;
* ``no_improvement``: no metric regressed, and none is strictly lower;
* ``promote``: no metric regressed and at least one is strictly lower.

A metric is comparable only when both sides counted something (``of`` above 0); the
others are reported as ``not_comparable`` and never decide. The gate only reads: it never
promotes anything itself, so a human still merges the candidate.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from herdr_kit.orchestration.domain.failure_mining import FailureReport, HarnessFailures
    from herdr_kit.orchestration.domain.run_report import Rate

Document = dict[str, object]
_RATES: dict[str, Callable[[HarnessFailures], Rate]] = {
    "planning_failed": lambda group: group.planning_failed,
    "first_review_failed": lambda group: group.first_review_failed,
    "capped": lambda group: group.capped,
    "verification_failed": lambda group: group.verification_failed,
}


class GateVerdict(StrEnum):
    PROMOTE = "promote"
    REJECT = "reject"
    NO_IMPROVEMENT = "no_improvement"
    INSUFFICIENT = "insufficient"


class MetricOutcome(StrEnum):
    IMPROVED = "improved"
    REGRESSED = "regressed"
    UNCHANGED = "unchanged"
    NOT_COMPARABLE = "not_comparable"


@dataclass(frozen=True, slots=True)
class MetricComparison:
    name: str
    baseline: Rate | None
    """``None`` when the baseline has no runs."""
    candidate: Rate | None

    @property
    def outcome(self) -> MetricOutcome:
        before = None if self.baseline is None else self.baseline.ratio
        after = None if self.candidate is None else self.candidate.ratio
        if before is None or after is None:
            return MetricOutcome.NOT_COMPARABLE
        if after < before:
            return MetricOutcome.IMPROVED
        if after > before:
            return MetricOutcome.REGRESSED
        return MetricOutcome.UNCHANGED

    def to_document(self) -> Document:
        return {
            "name": self.name,
            "baseline": None if self.baseline is None else self.baseline.to_document(),
            "candidate": None if self.candidate is None else self.candidate.to_document(),
            "outcome": self.outcome.value,
        }


@dataclass(frozen=True, slots=True)
class GateDecision:
    baseline: str
    candidate: str
    baseline_runs: int
    candidate_runs: int
    min_runs: int
    metrics: tuple[MetricComparison, ...]
    verdict: GateVerdict

    def count(self, outcome: MetricOutcome) -> int:
        return sum(metric.outcome is outcome for metric in self.metrics)

    def to_document(self) -> Document:
        return {
            "baseline": self.baseline,
            "candidate": self.candidate,
            "baseline_runs": self.baseline_runs,
            "candidate_runs": self.candidate_runs,
            "min_runs": self.min_runs,
            "metrics": [metric.to_document() for metric in self.metrics],
            "verdict": self.verdict.value,
        }


def evaluate_gate(
    report: FailureReport, *, baseline: str, candidate: str, min_runs: int
) -> GateDecision:
    """Compare ``candidate`` with ``baseline`` on ``report``'s groups.

    Raises:
        ValueError: both ids are the same, or ``min_runs`` is below 1.
    """
    if baseline == candidate:
        msg = "gate: --baseline and --candidate must be different harness ids"
        raise ValueError(msg)
    if min_runs < 1:
        msg = f"gate: --min-runs must be 1 or more, got {min_runs}"
        raise ValueError(msg)
    groups = {group.harness: group for group in report.groups}
    before, after = groups.get(baseline), groups.get(candidate)
    metrics = tuple(
        MetricComparison(
            name,
            None if before is None else rate_of(before),
            None if after is None else rate_of(after),
        )
        for name, rate_of in _RATES.items()
    )
    before_runs = 0 if before is None else before.runs
    after_runs = 0 if after is None else after.runs
    return GateDecision(
        baseline=baseline,
        candidate=candidate,
        baseline_runs=before_runs,
        candidate_runs=after_runs,
        min_runs=min_runs,
        metrics=metrics,
        verdict=_verdict(metrics, min(before_runs, after_runs) >= min_runs),
    )


def _verdict(metrics: tuple[MetricComparison, ...], enough_runs: bool) -> GateVerdict:
    outcomes = {metric.outcome for metric in metrics}
    if not enough_runs:
        return GateVerdict.INSUFFICIENT
    if MetricOutcome.REGRESSED in outcomes:
        return GateVerdict.REJECT
    if MetricOutcome.IMPROVED in outcomes:
        return GateVerdict.PROMOTE
    return GateVerdict.NO_IMPROVEMENT

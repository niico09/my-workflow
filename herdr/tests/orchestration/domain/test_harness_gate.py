"""The candidate-vs-baseline harness gate over failure-mining rates."""

from __future__ import annotations

import pytest

from herdr_kit.orchestration.domain.failure_mining import RunJournal, mine_failures
from herdr_kit.orchestration.domain.harness_gate import (
    GateDecision,
    GateVerdict,
    MetricOutcome,
    evaluate_gate,
)
from herdr_kit.orchestration.domain.journal import JournalEntry

BASE = "builtin@1.0.0+aaaa1111"
CAND = "variant@2.0.0+bbbb2222"


def entry(kind: str, **detail: str) -> JournalEntry:
    return JournalEntry("2026-12-09T10:00:00+00:00", kind, detail)


def run(run_id: str, harness: str, *events: JournalEntry) -> RunJournal:
    call = entry("agent_call", role="planner", backend="claude", harness=harness)
    return RunJournal(run_id, (call, *events))


def planning_failed() -> JournalEntry:
    return entry("planning_failed", reason="invalid")


def verification(verdict: str) -> JournalEntry:
    return entry("verification", verdict=verdict, report="report.md")


def runs(harness: str, count: int, *events: JournalEntry) -> list[RunJournal]:
    return [run(f"{harness}-{n}", harness, *events) for n in range(count)]


def decide(*journals: list[RunJournal], min_runs: int = 3) -> GateDecision:
    report = mine_failures([journal for group in journals for journal in group])
    return evaluate_gate(report, baseline=BASE, candidate=CAND, min_runs=min_runs)


def test_promotes_a_candidate_that_improves_a_rate_and_regresses_none() -> None:
    decision = decide(runs(BASE, 3, planning_failed()), runs(CAND, 3))

    assert decision.verdict is GateVerdict.PROMOTE
    outcomes = {metric.name: metric.outcome for metric in decision.metrics}
    assert outcomes["planning_failed"] is MetricOutcome.IMPROVED
    assert outcomes["capped"] is MetricOutcome.NOT_COMPARABLE
    assert decision.baseline_runs == 3
    assert decision.candidate_runs == 3


def test_rejects_a_candidate_that_regresses_any_rate_even_if_another_improves() -> None:
    decision = decide(
        runs(BASE, 3, planning_failed(), verification("passed")),
        runs(CAND, 3, verification("failed")),
    )

    assert decision.verdict is GateVerdict.REJECT
    outcomes = {metric.name: metric.outcome for metric in decision.metrics}
    assert outcomes["planning_failed"] is MetricOutcome.IMPROVED
    assert outcomes["verification_failed"] is MetricOutcome.REGRESSED


def test_does_not_promote_a_candidate_with_equal_rates() -> None:
    decision = decide(runs(BASE, 3, verification("passed")), runs(CAND, 3, verification("passed")))

    assert decision.verdict is GateVerdict.NO_IMPROVEMENT
    outcomes = {metric.name: metric.outcome for metric in decision.metrics}
    assert outcomes["verification_failed"] is MetricOutcome.UNCHANGED


def test_needs_min_runs_on_both_sides() -> None:
    few_candidate = decide(runs(BASE, 3, planning_failed()), runs(CAND, 2))
    no_baseline = decide(runs(CAND, 5))

    assert few_candidate.verdict is GateVerdict.INSUFFICIENT
    assert no_baseline.verdict is GateVerdict.INSUFFICIENT
    assert no_baseline.baseline_runs == 0


def test_min_runs_is_configurable() -> None:
    decision = decide(runs(BASE, 1, planning_failed()), runs(CAND, 1), min_runs=1)

    assert decision.verdict is GateVerdict.PROMOTE


@pytest.mark.parametrize(("baseline", "candidate", "min_runs"), [(BASE, BASE, 3), (BASE, CAND, 0)])
def test_refuses_the_same_id_or_a_min_runs_below_one(
    baseline: str, candidate: str, min_runs: int
) -> None:
    with pytest.raises(ValueError, match=r"^gate: "):
        evaluate_gate(mine_failures([]), baseline=baseline, candidate=candidate, min_runs=min_runs)

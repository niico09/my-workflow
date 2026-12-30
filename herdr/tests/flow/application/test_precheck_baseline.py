"""Which blocking failures the base has too, given what each check does there."""

from __future__ import annotations

from herdr_kit.flow.application.precheck_baseline import with_pre_existing
from herdr_kit.flow.domain.checks_gate import (
    CheckRunResult,
    PreReviewCheck,
    evaluate_prechecks,
)
from herdr_kit.flow.domain.tests_gate import classify

BUILD = PreReviewCheck("build", ("build",))
TESTS = PreReviewCheck("tests", ("tests",), kind="tests")
LINT = PreReviewCheck("lint", ("lint",))


class Base:
    """The base: what each check gives there, and which ones were asked for."""

    def __init__(self, *results: CheckRunResult) -> None:
        self._results = {result.check: result for result in results}
        self.ran: list[str] = []

    def run(self, check: PreReviewCheck) -> CheckRunResult:
        self.ran.append(check.name)
        return self._results[check]


def passed(check: PreReviewCheck) -> CheckRunResult:
    return CheckRunResult(check, 0, "fine", executed_tests=5)


def failed(check: PreReviewCheck, output: str = "FAIL a") -> CheckRunResult:
    return CheckRunResult(check, 1, output)


def test_earlier_checks_run_on_the_base_and_later_ones_do_not() -> None:
    outcome = evaluate_prechecks([passed(BUILD), failed(TESTS), passed(LINT)])
    base = Base(passed(BUILD), failed(TESTS))

    judged = with_pre_existing(outcome, base.run)

    assert base.ran == ["build", "tests"]
    assert judged.pre_existing == (failed(TESTS),)
    assert judged.needs_human


def test_nothing_is_compared_after_a_step_that_only_fails_on_the_base() -> None:
    outcome = evaluate_prechecks([passed(BUILD), failed(TESTS)])

    judged = with_pre_existing(outcome, Base(failed(BUILD), failed(TESTS)).run)

    assert judged.pre_existing == ()
    assert not judged.needs_human


def test_one_failure_of_the_diff_is_enough_for_the_developer() -> None:
    outcome = evaluate_prechecks([failed(BUILD), failed(TESTS, "FAIL new")])

    judged = with_pre_existing(outcome, Base(failed(BUILD), failed(TESTS)).run)

    assert judged.pre_existing == (failed(BUILD),)
    assert not judged.needs_human


def test_too_few_tests_is_the_diffs_and_never_runs_the_base() -> None:
    none_ran = CheckRunResult(TESTS, 0, "", executed_tests=0)
    outcome = evaluate_prechecks([none_ran], change=classify(["src/a.py"]), baseline=3)
    base = Base()

    judged = with_pre_existing(outcome, base.run)

    assert not outcome.passed
    assert (base.ran, judged.needs_human) == ([], False)

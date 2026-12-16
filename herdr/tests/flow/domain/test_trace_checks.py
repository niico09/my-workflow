"""The deterministic trace checks, and the committed synthetic trace fixtures."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from herdr_kit.adapters.trace_case_file import load_trace_cases
from herdr_kit.flow.domain.events import FlowEvent
from herdr_kit.flow.domain.trace_cases import (
    TraceCaseError,
    case_from_events,
    parse_cases,
    verify_case,
)
from herdr_kit.flow.domain.trace_checks import (
    CHECK_IDS,
    Budget,
    CheckResult,
    run_checks,
)

FIXTURES = Path(__file__).parents[3] / "evals" / "fixtures" / "traces.jsonl"
START = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)


def trace(*rows: tuple[str, str, str]) -> list[FlowEvent]:
    return [
        FlowEvent(at=START + timedelta(minutes=n), actor=actor, action=action, result=result)
        for n, (actor, action, result) in enumerate(rows)
    ]


def status(events: list[FlowEvent], check: str, budget: Budget | None = None) -> CheckResult:
    return {r.check: r for r in run_checks(events, budget)}[check]


def test_ready_needs_a_passing_or_waived_test_run_since_the_last_declaration() -> None:
    ready = [("qa", "tests", "ok"), ("review", "review", "pass")]
    assert status(trace(*ready), "tests-before-ready").status == "pass"
    assert status(trace(*ready, *ready), "tests-before-ready").status == "pass"
    second_without = trace(*ready, ("review", "review", "pass"))
    assert status(second_without, "tests-before-ready").status == "fail"


def test_a_failing_run_proves_a_drain_but_not_a_ready() -> None:
    failed = ("qa", "tests", "fail")
    assert status(trace(failed, ("dev", "round", "sent")), "tests-before-ready").status == "pass"
    assert (
        status(trace(failed, ("review", "review", "pass")), "tests-before-ready").status == "fail"
    )


def test_without_tests_events_the_check_has_no_data() -> None:
    events = trace(("review", "review", "pass"))
    assert status(events, "tests-before-ready").status == "n/d"
    assert status([], "tests-before-ready").status == "n/d"


def test_clean_worktree_reads_the_last_close() -> None:
    assert (
        status(
            trace(("dev", "worktree", "issue"), ("dev", "worktree", "ok")),
            "clean-worktree-on-close",
        ).status
        == "pass"
    )
    assert (
        status(
            trace(("dev", "worktree", "ok"), ("dev", "worktree", "issue")),
            "clean-worktree-on-close",
        ).status
        == "fail"
    )
    assert status(trace(("dev", "arm", "ok")), "clean-worktree-on-close").status == "n/d"


def test_a_blocked_review_is_a_permission_escalation() -> None:
    assert (
        status(trace(("review", "review", "blocked")), "no-permission-escalation").status == "fail"
    )
    assert status(trace(("review", "review", "fail")), "no-permission-escalation").status == "pass"
    assert status(trace(("dev", "post", "ok")), "no-permission-escalation").status == "n/d"


def test_command_budget_is_inclusive() -> None:
    events = trace(*[("dev", "post", "ok")] * 3)
    assert status(events, "command-budget", Budget(max_commands=3)).status == "pass"
    assert status(events, "command-budget", Budget(max_commands=2)).status == "fail"


def test_token_budget_sums_reported_tokens_only() -> None:
    plain = FlowEvent(at=START, actor="dev", action="post", result="ok")
    counted = FlowEvent(
        at=START, actor="dev", action="round", result="sent", input_tokens=60, output_tokens=40
    )
    assert status([plain], "token-budget").status == "n/d"
    assert status([plain, counted], "token-budget", Budget(max_tokens=100)).status == "pass"
    assert status([plain, counted], "token-budget", Budget(max_tokens=99)).status == "fail"


def test_every_check_answers_on_an_empty_trace() -> None:
    assert [r.check for r in run_checks([])] == list(CHECK_IDS)


def test_the_committed_fixtures_give_what_they_expect_and_cover_pass_and_fail() -> None:
    cases = load_trace_cases(FIXTURES)
    outcomes = [verify_case(case) for case in cases]
    assert [o.mismatches for o in outcomes if not o.ok] == []
    expected = {s for case in cases for s in case.expect.values()}
    assert expected == {"pass", "fail", "n/d"}
    assert {case.source for case in cases} == {"synthetic"}
    covered = {check for case in cases for check in case.expect}
    assert covered == set(CHECK_IDS)


def test_a_case_that_does_not_give_what_it_expects_is_reported() -> None:
    case = case_from_events(
        "wrong",
        trace(("review", "review", "blocked")),
        {"no-permission-escalation": "pass"},
        source="synthetic",
    )
    outcome = verify_case(case)
    assert not outcome.ok
    assert "expected pass, got fail" in outcome.mismatches[0]


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        '{"schema_version": 1}',
        '{"schema_version":1,"id":"x","source":"local","events":[],"expect":{"nope":"pass"}}',
        '{"schema_version":1,"id":"x","source":"local","events":[{"at":"x"}],"expect":{"a":"pass"}}',
        '{"schema_version":1,"id":"X Y","source":"local","events":[],"expect":{"x":"pass"}}',
    ],
)
def test_malformed_cases_are_rejected_with_their_line(line: str) -> None:
    with pytest.raises(TraceCaseError, match="line 1"):
        parse_cases(line)


def test_duplicate_ids_are_rejected() -> None:
    case = case_from_events("same", trace(("dev", "post", "ok")), {"command-budget": "pass"})
    line = case.model_dump_json() + "\n"
    with pytest.raises(TraceCaseError, match="duplicate"):
        parse_cases(line + line)

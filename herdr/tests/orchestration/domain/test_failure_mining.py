"""``herdr-orq failures``' aggregation of run journals per harness id."""

from __future__ import annotations

from herdr_kit.orchestration.domain.failure_mining import (
    UNKNOWN_HARNESS,
    FailureKind,
    RunJournal,
    mine_failures,
)
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.orchestration.domain.run_report import Rate

H1 = "builtin@1.0.0+aaaa1111"
H2 = "variant@2.0.0+bbbb2222"


def entry(minute: int, kind: str, **detail: str) -> JournalEntry:
    return JournalEntry(f"2026-12-09T10:{minute:02d}:00+00:00", kind, detail)


def call(harness: str | None, role: str = "planner") -> JournalEntry:
    detail = {"role": role, "backend": "claude"}
    if harness:
        detail["harness"] = harness
    return JournalEntry("2026-12-09T10:00:00+00:00", "agent_call", detail)


def rounds(task: str, *numbers: int, capped: bool = False) -> list[JournalEntry]:
    events = [
        entry(10 + n, "task_round", task=task, round=str(n), state="developing", final="no")
        for n in numbers[:-1]
    ]
    last = numbers[-1]
    state = "capped" if capped else "pr_open"
    events.append(entry(20, "task_round", task=task, round=str(last), state=state, final="yes"))
    return events


def run(run_id: str, *events: JournalEntry) -> RunJournal:
    return RunJournal(run_id, tuple(events))


def test_runs_are_grouped_by_the_harness_of_their_agent_calls() -> None:
    report = mine_failures(
        [
            run("r1", call(H1), *rounds("t1", 0)),
            run("r2", call(H2), *rounds("t1", 0)),
            run("r3", *rounds("t1", 0)),  # journal written before the harness field
            run("r4", call(H1), call(H2, role="e2e_brief")),  # both harnesses: once per id
        ]
    )

    groups = {group.harness: group for group in report.groups}
    assert [group.harness for group in report.groups] == sorted(groups)
    assert groups[H1].runs == 2
    assert groups[H2].runs == 2
    assert groups[UNKNOWN_HARNESS].runs == 1
    assert groups[H1].tasks == 1


def test_a_task_that_needed_a_correction_round_failed_its_first_review() -> None:
    report = mine_failures(
        [run("r1", call(H1), *rounds("t1", 0), *rounds("t2", 0, 1, 2), *rounds("t3", 1))]
    )

    [group] = report.groups
    assert group.first_review_failed == Rate(2, 3)
    failed = [f for f in group.failures if f.kind is FailureKind.FIRST_REVIEW_FAILED]
    assert [(f.task, f.locator) for f in failed] == [("t2", "round 2"), ("t3", "round 1")]


def test_tasks_without_task_round_are_left_out_of_the_first_review_denominator() -> None:
    capped_old = entry(
        5, "task_status", task="t1", detail="round cap reached (round 3)", **{"to": "capped"}
    )
    report = mine_failures([run("r1", call(H1), capped_old, *rounds("t2", 0))])

    [group] = report.groups
    assert group.first_review_failed == Rate(0, 1)
    assert group.tasks == 2


def test_a_capped_task_points_at_its_impossible_file_or_the_round_of_its_cap() -> None:
    report = mine_failures(
        [
            run(
                "r1",
                call(H1),
                *rounds("t1", 0, 1, 2, capped=True),
                entry(21, "task_status", task="t1", **{"from": "developing", "to": "capped"}),
                entry(21, "impossible", task="t1", path="/runs/r1/IMPOSSIBLE/t1.md"),
                entry(
                    5, "task_status", task="t2", detail="round cap reached (round 3)", to="capped"
                ),
                *rounds("t3", 0),
            )
        ]
    )

    [group] = report.groups
    assert group.capped == Rate(2, 3)
    capped = [(f.task, f.locator) for f in group.failures if f.kind is FailureKind.CAPPED]
    assert capped == [("t1", "/runs/r1/IMPOSSIBLE/t1.md"), ("t2", "round 3")]


def test_planning_failures_count_runs_and_never_carry_the_error_text() -> None:
    secret_error = "planner said ANTHROPIC_API_KEY=sk-abcdefghijklmnopqrstuv"  # noqa: S105 (fake)
    report = mine_failures(
        [
            run("r1", call(H1), entry(1, "planning_failed", error=secret_error)),
            run(
                "r1b", call(H1), entry(1, "planning_failed", error="x"), entry(2, "planning_failed")
            ),
            run("r2", call(H1)),
        ]
    )

    [group] = report.groups
    assert group.planning_failed == Rate(2, 3)
    failed = [f for f in group.failures if f.kind is FailureKind.PLANNING_FAILED]
    assert [(f.run_id, f.task, f.locator) for f in failed] == [
        ("r1", None, "1 event(s)"),
        ("r1b", None, "2 event(s)"),
    ]
    assert "sk-" not in str(report.to_document())
    assert "planner said" not in str(report.to_document())


def test_verification_attempts_that_did_not_pass_point_at_their_report() -> None:
    report = mine_failures(
        [
            run(
                "r1",
                call(H1),
                entry(30, "verification_started"),
                entry(31, "verification", verdict="failed", report="/runs/r1/report.md"),
                entry(32, "verification_started"),
                entry(33, "verification", verdict="passed", report="/runs/r1/report.md"),
                entry(34, "verification_started"),  # interrupted: no verdict, not counted
            )
        ]
    )

    [group] = report.groups
    assert group.verification_failed == Rate(1, 2)
    failed = [f for f in group.failures if f.kind is FailureKind.VERIFICATION_FAILED]
    assert [(f.task, f.locator) for f in failed] == [(None, "/runs/r1/report.md")]


def test_the_harness_filter_keeps_one_group_and_an_unknown_id_keeps_none() -> None:
    runs = [run("r1", call(H1)), run("r2", call(H2)), run("r3")]

    assert [g.harness for g in mine_failures(runs, harness=H2).groups] == [H2]
    assert [g.harness for g in mine_failures(runs, harness=UNKNOWN_HARNESS).groups] == [
        UNKNOWN_HARNESS
    ]
    assert mine_failures(runs, harness="nope@0+0").groups == ()


def test_credential_shaped_identifiers_are_masked() -> None:
    token = "ghp_" + "A1" * 15
    report = mine_failures(
        [run("r1", call(H1), entry(5, "impossible", task="t1", path=f"/runs/{token}/t1.md"))]
    )

    assert token not in str(report.to_document())
    assert "***" in str(report.to_document())


def test_failures_are_sorted_by_run_id() -> None:
    report = mine_failures(
        [
            run("r2", call(H1), entry(1, "planning_failed")),
            run("r1", call(H1), entry(1, "planning_failed")),
        ]
    )

    [group] = report.groups
    assert [f.run_id for f in group.failures] == ["r1", "r2"]

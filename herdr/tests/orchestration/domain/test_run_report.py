"""``herdr-orq report``'s analysis of a run, on synthetic journals."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.orchestration.domain.run import RunId, RunPhase, RunState, TaskRecord
from herdr_kit.orchestration.domain.run_report import (
    Rate,
    aggregate,
    build_run_report,
)
from herdr_kit.orchestration.domain.schedule import TaskStatus
from herdr_kit.planning.domain.plan import Plan, PlannedTask

T0 = datetime(2026, 11, 27, 18, 0, 0, tzinfo=UTC)


def at(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat()


def event(minutes: float, kind: str, **detail: str) -> JournalEntry:
    return JournalEntry(at(minutes), kind, detail)


def move(minutes: float, source: str, target: str) -> JournalEntry:
    return event(minutes, "transition", **{"from": source, "to": target})


def task_status(minutes: float, task: str, source: str, target: str, **more: str) -> JournalEntry:
    return event(minutes, "task_status", task=task, **{"from": source, "to": target}, **more)


def plan_of(*ids_and_repos: tuple[str, str]) -> Plan:
    return Plan(
        scope="scope",
        tasks=tuple(
            PlannedTask(id=i, repo=r, branch=f"b-{i}", title=i, body="body")
            for i, r in ids_and_repos
        ),
    )


def state_of(
    phase: RunPhase,
    tasks: dict[str, TaskRecord],
    *,
    backend: str | None = "claude",
    fallback_at: str | None = None,
) -> RunState:
    return RunState(
        run_id=RunId.parse("20261127-180000-sample"),
        parent="/work/Acme",
        task="Sample task\nsecond line",
        ticket="ACME-1",
        phase=phase,
        created_at=at(0),
        updated_at=at(0),
        backend=backend,
        fallback_activated_at=fallback_at,
        tasks=tasks,
    )


def pr_open(url: str) -> TaskRecord:
    return TaskRecord(status=TaskStatus.PR_OPEN, flow_key="repo@b", pr_url=url)


def clean_run() -> tuple[RunState, Plan, list[JournalEntry]]:
    """Planned, dispatched, one PR, verified at the first attempt without repair."""
    events = [
        event(0, "created"),
        move(1, "planning", "planned"),
        move(2, "planned", "dispatching"),
        task_status(2, "t1", "pending", "armed"),
        task_status(3, "t1", "armed", "developing"),
        move(3, "dispatching", "waiting"),
        task_status(33, "t1", "developing", "pr_open", pr_url="https://gh/pr/1"),
        move(33, "waiting", "integrating"),
        event(33, "verification_started"),
        event(33.5, "integration_ref", task="t1", pr="https://gh/pr/1", ref="origin/b-t1"),
        move(33.5, "integrating", "verifying"),
        event(40, "guard", verdict="passed", rounds="draft passed"),
        move(40, "verifying", "done"),
        event(40, "verification", verdict="passed"),
    ]
    state = state_of(RunPhase.DONE, {"t1": pr_open("https://gh/pr/1")})
    return state, plan_of(("t1", "acme-be")), events


def test_a_clean_run_reports_phases_tasks_and_a_first_attempt_pass() -> None:
    state, plan, events = clean_run()

    report = build_run_report(state, plan, events)

    assert report.final_phase == "done"
    assert report.task == "Sample task"
    assert report.wall_s == 40 * 60
    assert report.phase_s == {
        "planning": 60.0,
        "planned": 60.0,
        "dispatching": 60.0,
        "waiting": 30 * 60.0,
        "integrating": 30.0,
        "verifying": 6.5 * 60,
    }
    assert report.open_phase is None
    assert report.active_s == 40 * 60
    [task] = report.tasks
    assert (task.task_id, task.repo, task.status) == ("t1", "acme-be", "pr_open")
    assert task.time_to_pr_s == 31 * 60
    assert (task.capped_count, task.rounds_at_cap) == (0, None)
    assert report.first_attempt_passed is True
    assert report.passed_without_repair is True
    assert report.fallback.used is False
    assert report.last_report_conflict is None


def test_unrecorded_facts_stay_unknown_instead_of_being_guessed() -> None:
    state, plan, events = clean_run()

    document = build_run_report(state, plan, events).to_document()

    assert document["planning"] == {"failures": 0, "attempts": None, "repaired": None}
    task = document["tasks"][0]  # type: ignore[index]
    assert task["rounds_at_cap"] is None  # type: ignore[index]
    assert task["rounds"] is None  # type: ignore[index]
    assert document["usage"] is None
    gaps = " | ".join(document["gaps"])  # type: ignore[arg-type]
    assert "no plan_attempts event" in gaps
    assert "no task_round event" in gaps
    assert "no agent_call event" in gaps


def test_a_capped_task_a_human_repoll_and_two_verifications_are_told_apart() -> None:
    events = [
        event(0, "created"),
        move(1, "planning", "planned"),
        move(2, "planned", "dispatching"),
        task_status(2, "t1", "pending", "armed"),
        move(3, "dispatching", "waiting"),
        task_status(
            30, "t1", "armed", "capped", detail="round cap reached (round 2): a human decides"
        ),
        move(30, "waiting", "failed"),
        event(300, "repoll", rechecked="t1", moved="t1"),
        task_status(300, "t1", "capped", "pr_open", pr_url="https://gh/pr/1"),
        move(300, "failed", "waiting"),
        move(300, "waiting", "integrating"),
        event(300, "verification_started"),
        move(301, "integrating", "verifying"),
        event(310, "guard", verdict="passed", rounds="draft passed; repair passed"),
        move(310, "verifying", "failed"),
        event(310, "verification", verdict="failed"),
        move(400, "failed", "integrating"),
        event(400, "verification_started"),
        move(401, "integrating", "verifying"),
        event(410, "guard", verdict="passed", rounds="draft passed"),
        move(410, "verifying", "done"),
        event(410, "verification", verdict="passed"),
        event(420, "stopped", cancel="no"),
    ]
    state = state_of(RunPhase.DONE, {"t1": pr_open("https://gh/pr/1")})

    report = build_run_report(state, plan_of(("t1", "acme-be")), events)

    [task] = report.tasks
    assert (task.capped_count, task.rounds_at_cap) == (1, 2)
    assert (task.rounds, task.rounds_source) == (2, "cap_detail")  # an older journal
    assert report.repolls == 1
    assert report.stops == 1
    assert [a.verdict for a in report.attempts] == ["failed", "passed"]
    assert [a.e2e_repair for a in report.attempts] == [True, False]
    assert report.first_attempt_passed is False
    assert report.passed_without_repair is False
    assert (
        report.phase_s["failed"] == (300 - 30) * 60 + (400 - 310) * 60 - (400 - 310) * 60 + 90 * 60
    )
    assert report.active_s is not None
    assert report.wall_s == 420 * 60
    assert report.active_s < report.wall_s


def test_an_attempt_that_never_reached_verifying_is_an_integration_failure() -> None:
    events = [
        event(0, "created"),
        move(1, "planning", "planned"),
        move(2, "planned", "dispatching"),
        move(3, "dispatching", "waiting"),
        move(10, "waiting", "integrating"),
        event(10, "verification_started"),
        move(10.1, "integrating", "failed"),
        event(10.1, "verification", verdict="failed"),
    ]
    state = state_of(RunPhase.FAILED, {"t1": pr_open("https://gh/pr/1")})
    conflict = "# QA Run\n\n- merge conflict integrating b-t1 into acme-be\n"

    report = build_run_report(state, plan_of(("t1", "acme-be")), events, conflict)

    [attempt] = report.attempts
    assert attempt.integration_ok is False
    assert attempt.guard is None
    assert attempt.e2e_repair is None
    assert report.passed_without_repair is False
    assert report.last_report_conflict is True
    assert (
        build_run_report(
            state, plan_of(("t1", "acme-be")), events, "# QA Run\n"
        ).last_report_conflict
        is False
    )


def test_an_unfinished_attempt_and_an_open_phase_are_marked_not_counted() -> None:
    events = [
        event(0, "created"),
        move(1, "planning", "planned"),
        move(2, "planned", "dispatching"),
        move(3, "dispatching", "waiting"),
    ]
    state = state_of(RunPhase.WAITING, {})

    report = build_run_report(state, None, events)

    assert report.open_phase == "waiting"
    assert "waiting" not in report.phase_s
    assert report.attempts == ()
    assert report.first_attempt_passed is None


def test_a_backend_switch_is_a_fallback_and_planning_failures_are_counted() -> None:
    events = [
        event(0, "created"),
        event(0.5, "planning_failed", error="boom"),
        event(1, "backend_switch", **{"from": "claude", "to": "pi", "reason": "quota"}),
        move(2, "planning", "planned"),
    ]
    state = state_of(RunPhase.PLANNED, {}, backend="pi", fallback_at=at(1))

    report = build_run_report(state, None, events)

    assert report.fallback.used is True
    assert report.fallback.switches == ({"from": "claude", "to": "pi", "reason": "quota"},)
    assert report.planning_failures == 1


def test_events_with_unreadable_timestamps_are_skipped_not_fatal() -> None:
    state, plan, events = clean_run()
    events.insert(3, JournalEntry("not a time", "transition", {"from": "x", "to": "y"}))

    report = build_run_report(state, plan, events)

    assert report.wall_s == 40 * 60
    assert "y" not in report.phase_s


def test_naive_timestamps_are_read_as_utc() -> None:
    state, plan, _ = clean_run()
    events = [
        JournalEntry("2026-11-27T18:00:00", "created", {}),
        JournalEntry("2026-11-27T18:05:00", "transition", {"from": "planning", "to": "planned"}),
    ]

    assert build_run_report(state, plan, events).phase_s == {"planning": 300.0}


def test_aggregates_use_only_the_cases_that_have_data() -> None:
    clean_state, clean_plan, clean_events = clean_run()
    clean = build_run_report(clean_state, clean_plan, clean_events)
    stuck = build_run_report(
        state_of(RunPhase.WAITING, {}), None, [event(0, "created"), move(1, "planning", "planned")]
    )

    total = aggregate([clean, stuck])

    assert total.runs == 2
    assert total.final_phases == {"done": 1, "waiting": 1}
    assert total.done == Rate(1, 2)
    assert total.runs_verified == 1
    assert total.first_attempt_passed == Rate(1, 1)
    assert total.passed_without_repair == Rate(1, 1)
    assert total.plan_repaired == Rate(0, 0)
    assert total.plan_repaired.ratio is None
    assert total.tasks_total == 1
    assert total.tasks_capped == Rate(0, 1)
    assert total.wall_s_mean == (40 * 60 + 60) / 2
    assert total.phase_s_mean["planning"] == 60.0
    assert total.gaps == clean.gaps
    assert total.runs_with_calls == Rate(0, 2)
    assert total.cost_usd_total is None


def test_aggregating_nothing_gives_empty_rates_not_errors() -> None:
    total = aggregate([])

    assert total.runs == 0
    assert total.done.ratio is None
    assert total.wall_s_mean is None


def task_round(minutes: float, number: int, state: str, *, final: bool = False) -> JournalEntry:
    previous = str(number - 1) if number else "-"
    return event(
        minutes,
        "task_round",
        task="t1",
        round=str(number),
        **{"from": previous},
        state=state,
        final="yes" if final else "no",
    )


def call(minutes: float, role: str, backend: str, **usage: str) -> JournalEntry:
    return event(minutes, "agent_call", role=role, backend=backend, **usage)


def journaled_run() -> tuple[RunState, Plan, list[JournalEntry]]:
    """What herdr-orq writes today: planned after one repair, a task that needed two
    correction rounds, an integration conflict, then a verification that E2E-repaired."""
    events = [
        event(0, "created"),
        call(0.5, "planner", "claude", input_tokens="1000"),
        call(0.8, "planner", "claude", input_tokens="1500"),
        event(0.9, "plan_attempts", attempts="2", backend="claude", repaired="yes"),
        move(1, "planning", "planned"),
        move(2, "planned", "dispatching"),
        task_status(2, "t1", "pending", "armed"),
        move(3, "dispatching", "waiting"),
        task_round(5, 0, "developing"),
        task_round(15, 1, "developing"),
        task_round(25, 2, "pr_open", final=True),
        task_status(25, "t1", "developing", "pr_open", pr_url="https://gh/pr/1"),
        move(25, "waiting", "integrating"),
        event(26, "verification_started"),
        event(
            26.5, "integration_failed", cause="conflict", repo="acme-be", branch="origin/b-t1",
            files="a.ts, b.ts",
        ),
        move(26.5, "integrating", "failed"),
        event(26.5, "verification", verdict="failed"),
        move(60, "failed", "integrating"),
        event(60, "verification_started"),
        move(61, "integrating", "verifying"),
        call(62, "e2e_brief", "claude", output_tokens="200", cost_usd="0.05"),
        call(65, "e2e_draft", "pi", input_tokens="9000", output_tokens="800"),
        call(80, "e2e_repair", "pi"),
        event(
            85, "e2e_result", first_run="failed", first_exit_code="1", repair="passed",
            repair_exit_code="0", final="passed",
        ),
        event(85, "guard", verdict="passed", rounds="draft passed; repair passed"),
        move(85, "verifying", "done"),
        event(85, "verification", verdict="passed"),
    ]  # fmt: skip
    state = state_of(RunPhase.DONE, {"t1": pr_open("https://gh/pr/1")})
    return state, plan_of(("t1", "acme-be")), events


def test_the_new_events_answer_what_older_journals_had_to_infer() -> None:
    state, plan, events = journaled_run()

    report = build_run_report(state, plan, events)

    assert (report.plan_repaired, report.plan_attempts) == (True, 2)
    [task] = report.tasks
    assert (task.rounds, task.rounds_source) == (2, "task_round")
    assert task.rounds_at_cap is None
    first, second = report.attempts
    assert first.integration_ok is False
    assert first.integration_failure == {
        "cause": "conflict",
        "repo": "acme-be",
        "branch": "origin/b-t1",
        "files": "a.ts, b.ts",
    }
    assert second.integration_ok is True
    assert second.e2e is not None
    assert second.e2e["first_run"] == "failed"
    assert second.e2e_repair is True
    assert report.passed_without_repair is False
    assert report.first_attempt_passed is False


def test_the_e2e_result_wins_over_the_guard_summary_it_replaces() -> None:
    state, plan, events = journaled_run()
    contradicting = [
        e if e.kind != "guard" else event(85, "guard", verdict="passed", rounds="draft passed")
        for e in events
    ]

    report = build_run_report(state, plan, contradicting)

    assert report.attempts[1].e2e_repair is True


def test_a_cap_recorded_by_task_round_gives_the_round_of_the_cap() -> None:
    state, plan, events = journaled_run()
    capped = [
        *events[:8],
        task_round(9, 3, "capped", final=True),
    ]

    [task] = build_run_report(state, plan, capped).tasks

    assert (task.rounds_at_cap, task.rounds, task.rounds_source) == (3, 3, "task_round")


def test_usage_sums_only_what_backends_reported_and_never_invents_a_zero() -> None:
    state, plan, events = journaled_run()

    usage = build_run_report(state, plan, events).usage

    assert usage is not None
    assert usage.total.calls == 5
    assert usage.total.input_tokens == 1000 + 1500 + 9000
    assert usage.total.output_tokens == 200 + 800
    assert usage.total.cost_usd == 0.05
    assert usage.total.unreported == 1  # e2e_repair: the backend said nothing
    assert usage.by_role["planner"].calls == 2
    assert usage.by_role["planner"].output_tokens is None
    assert usage.by_role["e2e_repair"].input_tokens is None


def test_a_journal_with_the_new_events_has_few_gaps_and_names_the_ones_left() -> None:
    state, plan, events = journaled_run()

    gaps = build_run_report(state, plan, events).gaps

    assert gaps == (
        "why each round was sent: herdr-flow wait --json reports the round number only",
        "tokens: 1 call(s) reported none",
    )


def test_calls_without_any_usage_say_so_instead_of_reporting_zero() -> None:
    state, plan, events = journaled_run()
    bare = [call(0.5, "planner", "pi") for e in events if e.kind == "agent_call"]
    kept = [e for e in events if e.kind != "agent_call"]

    report = build_run_report(state, plan, [*kept[:1], *bare, *kept[1:]])

    assert report.usage is not None
    assert (report.usage.total.input_tokens, report.usage.total.cost_usd) == (None, None)
    assert any("no backend reported any for the 5 call(s)" in g for g in report.gaps)
    assert any(g.startswith("cost: no backend reported one") for g in report.gaps)


def test_aggregates_cover_rounds_plan_repairs_and_agent_usage() -> None:
    state, plan, events = journaled_run()
    new = build_run_report(state, plan, events)
    old_state, old_plan, old_events = clean_run()
    old = build_run_report(old_state, old_plan, old_events)

    total = aggregate([new, old])

    assert total.plan_repaired == Rate(1, 1)
    assert total.rounds_mean == 2.0  # the older journal has no rounds: not counted as zero
    assert total.tasks_corrected == Rate(1, 1)
    assert total.runs_with_calls == Rate(1, 2)
    assert total.agent_calls == 5
    assert total.input_tokens_mean == 11_500
    assert total.cost_usd_total == 0.05
    assert set(new.gaps) <= set(total.gaps)
    assert set(old.gaps) <= set(total.gaps)


def test_rounds_read_from_a_cap_text_never_feed_the_per_task_mean() -> None:
    """Only capped tasks have that text: averaging it would show the worst cases alone."""
    state = state_of(RunPhase.DONE, {"t1": pr_open("https://gh/pr/1")})
    events = [
        event(0, "created"),
        task_status(2, "t1", "pending", "armed"),
        task_status(30, "t1", "armed", "capped", detail="round cap reached (round 3): x"),
    ]

    report = build_run_report(state, plan_of(("t1", "acme-be")), events)
    total = aggregate([report])

    assert report.tasks[0].rounds == 3
    assert (total.rounds_mean, total.tasks_corrected) == (None, Rate(0, 0))
    assert total.rounds_at_cap_mean == 3.0

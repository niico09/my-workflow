"""DispatchRun: arm ready tasks, poll them on a tick loop, persist each tick, end the run."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from support.orchestration_fakes import (
    CAPPED,
    DEVELOPING,
    FakeFlowGateway,
    FakeNotifier,
    InMemoryRunStore,
    ManualClock,
    TickingClock,
    pr,
)
from support.planning_fixtures import plan, task

from herdr_kit.orchestration.application.dispatch_run import (
    DispatchRun,
    DispatchSettings,
    DispatchTimeoutError,
)
from herdr_kit.orchestration.application.ports import (
    ArmRequest,
    FlowAlreadyArmedError,
    FlowGatewayError,
    FlowState,
    FlowStatus,
)
from herdr_kit.orchestration.application.resume import (
    DispatchHandler,
    NothingToResumeError,
    RepollHandler,
    ResumeRun,
)
from herdr_kit.orchestration.domain.run import RunEvent, RunId, RunPhase, RunState, TaskRecord
from herdr_kit.orchestration.domain.schedule import TaskStatus
from herdr_kit.planning.domain.plan import Plan, PlanFormatError

if TYPE_CHECKING:
    from herdr_kit.planning.domain.plan import Plan

NOW = datetime(2026, 11, 27, 2, 15, 9, tzinfo=UTC)
BASES = {"acme-be": "main", "acme-fe": "development"}
URL = "https://github.com/acme/{}/pull/{}"

# back t1, front t2 (parallel thanks to the contract), back t3 stacked on t1
CONTRACT_FIRST = plan(
    task("t1", "acme-be", branch="acme-1-api"),
    task("t2", "acme-fe", branch="acme-1-screen"),
    task("t3", "acme-be", branch="acme-1-cache", depends_on=("t1",)),
    contract="POST /favorites -> 201",
)
T1, T2, T3 = "acme-be@acme-1-api", "acme-fe@acme-1-screen", "acme-be@acme-1-cache"


def planned_run(
    store: InMemoryRunStore, candidate: Plan, ticket: str | None = "ACME-1"
) -> RunState:
    state = RunState.start(RunId.new(NOW, "favoritos"), "/work/Acme", "favoritos", ticket, NOW)
    store.create(state)
    store.save_plan(state.run_id, candidate)
    planned = state.with_plan("plan.json", "claude", NOW).advance(RunEvent.PLANNED, NOW)
    store.save(planned)
    return planned


def make(
    flows: FakeFlowGateway,
    *,
    max_parallel: int = 3,
    timeout_s: float | None = None,
    clock: ManualClock | None = None,
    notifier: FakeNotifier | None = None,
) -> tuple[DispatchRun, InMemoryRunStore, ManualClock, FakeNotifier]:
    store, ticks, notes = InMemoryRunStore(), clock or ManualClock(), notifier or FakeNotifier()
    settings = DispatchSettings(
        max_parallel=max_parallel, poll_s=30.0, timeout_s=timeout_s, bases=BASES
    )
    return (
        DispatchRun(store, flows, notes, TickingClock(), ticks, settings=settings),
        store,
        ticks,
        notes,
    )


def test_a_contract_first_plan_runs_to_integrating_with_a_stacked_base() -> None:
    flows = FakeFlowGateway(
        polls={
            T1: [pr(URL.format("acme-be", 1))],
            T2: [DEVELOPING, pr(URL.format("acme-fe", 2))],
            T3: [pr(URL.format("acme-be", 3))],
        }
    )
    use_case, store, clock, _ = make(flows)
    state = planned_run(store, CONTRACT_FIRST)

    final = use_case.run(state)

    assert final.phase is RunPhase.INTEGRATING
    assert [(a.key, a.base, a.agent_suffix) for a in flows.armed] == [
        (T1, "main", "1t1"),
        (T2, "development", "1t2"),
        (T3, "acme-1-api", "1t3"),
    ]
    assert flows.armed[0].task_file == f"/runs/{state.run_id}/tasks/t1.md"
    assert final.statuses() == dict.fromkeys(("t1", "t2", "t3"), TaskStatus.PR_OPEN)
    assert final.tasks["t3"].pr_url == URL.format("acme-be", 3)
    assert store.load(state.run_id) == final
    phases = [e.detail["to"] for e in store.events(state.run_id) if e.kind == "transition"]
    assert phases == ["dispatching", "waiting", "integrating"]
    assert clock.sleeps == [30.0, 30.0]


def test_max_parallel_is_never_exceeded() -> None:
    in_flight_at_arm: list[int] = []
    flows = FakeFlowGateway(polls={T1: [pr("u1")], T2: [pr("u2")], T3: [pr("u3")]})
    use_case, store, _, _ = make(flows, max_parallel=1)
    state = planned_run(store, CONTRACT_FIRST)

    def count(_request: ArmRequest) -> None:
        current = store.load(state.run_id).statuses()
        in_flight_at_arm.append(
            sum(s in {TaskStatus.ARMED, TaskStatus.DEVELOPING} for s in current.values())
        )

    flows.on_arm = count

    final = use_case.run(state)

    assert final.phase is RunPhase.INTEGRATING
    assert [a.key for a in flows.armed] == [T1, T2, T3]
    assert in_flight_at_arm == [1, 1, 1]  # only the task being armed


def test_a_capped_task_blocks_its_dependents_notifies_and_fails_the_run() -> None:
    flows = FakeFlowGateway(polls={T1: [CAPPED], T2: [pr("u2")]})
    use_case, store, _, notes = make(flows)
    state = planned_run(store, CONTRACT_FIRST)

    final = use_case.run(state)

    assert final.phase is RunPhase.FAILED
    assert final.statuses() == {
        "t1": TaskStatus.CAPPED,
        "t2": TaskStatus.PR_OPEN,
        "t3": TaskStatus.BLOCKED,
    }
    assert [a.key for a in flows.armed] == [T1, T2]
    assert any("t1" in title and "capped" in title for title, _body in notes.sent)
    assert final.error is not None
    assert "t1" in final.error


def test_an_arm_failure_fails_that_task_only() -> None:
    flows = FakeFlowGateway(
        arm_errors={T2: FlowGatewayError("herdr-flow arm: exit 5: herdr is not running")},
        polls={T1: [pr("u1")], T3: [pr("u3")]},
    )
    use_case, store, _, notes = make(flows)
    state = planned_run(store, CONTRACT_FIRST)

    final = use_case.run(state)

    assert final.phase is RunPhase.FAILED
    assert final.statuses() == {
        "t1": TaskStatus.PR_OPEN,
        "t2": TaskStatus.FAILED,
        "t3": TaskStatus.PR_OPEN,
    }
    assert final.tasks["t2"].detail == "herdr-flow arm: exit 5: herdr is not running"
    assert [title for title, _body in notes.sent] == [
        "herdr-orq: task t2 failed",
        f"herdr-orq: run {final.run_id} failed",
    ]


def test_a_poll_failure_fails_the_task() -> None:
    flows = FakeFlowGateway(polls={T1: [FlowGatewayError("wait: exit 1")], T2: [pr("u2")]})
    use_case, store, _, _ = make(flows)

    final = use_case.run(planned_run(store, CONTRACT_FIRST))

    assert final.tasks["t1"].status is TaskStatus.FAILED
    assert final.tasks["t3"].status is TaskStatus.BLOCKED


def test_a_fresh_task_whose_agents_are_already_alive_fails() -> None:
    flows = FakeFlowGateway(
        arm_errors={T1: FlowAlreadyArmedError("flow already armed")}, polls={T2: [pr("u2")]}
    )
    use_case, store, _, _ = make(flows)

    final = use_case.run(planned_run(store, CONTRACT_FIRST))

    assert final.tasks["t1"].status is TaskStatus.FAILED


def test_resume_re_arms_an_armed_task_and_accepts_that_it_is_already_alive() -> None:
    flows = FakeFlowGateway(
        arm_errors={T1: FlowAlreadyArmedError("flow already armed")},
        polls={T1: [pr("u1")], T2: [pr("u2")], T3: [pr("u3")]},
    )
    use_case, store, _, _ = make(flows)
    state = planned_run(store, CONTRACT_FIRST).advance(RunEvent.DISPATCH_STARTED, NOW)
    state = state.with_tasks(
        {
            "t1": TaskRecord(TaskStatus.ARMED, T1, "1t1", "main"),
            "t2": TaskRecord(TaskStatus.PENDING, T2, "1t2"),
            "t3": TaskRecord(TaskStatus.PENDING, T3, "1t3"),
        },
        NOW,
    )
    store.save(state)

    handlers = {RunPhase.DISPATCHING: DispatchHandler(lambda: use_case)}
    outcome = ResumeRun(store, handlers).resume(state.run_id)

    assert outcome.state.phase is RunPhase.INTEGRATING
    assert [a.key for a in flows.armed][:2] == [T1, T2]


def test_the_timeout_keeps_the_run_resumable() -> None:
    use_case, store, clock, _ = make(FakeFlowGateway(), timeout_s=75)
    state = planned_run(store, CONTRACT_FIRST)

    with pytest.raises(DispatchTimeoutError, match="75"):
        use_case.run(state)

    assert clock.sleeps == [30.0, 30.0, 15.0]
    saved = store.load(state.run_id)
    assert saved.phase is RunPhase.DISPATCHING
    assert saved.tasks["t1"].status is TaskStatus.DEVELOPING


def test_ctrl_c_while_waiting_leaves_the_last_tick_persisted() -> None:
    clock = ManualClock(interrupt_after=1)
    use_case, store, _, _ = make(FakeFlowGateway(), clock=clock)
    state = planned_run(store, CONTRACT_FIRST)

    with pytest.raises(KeyboardInterrupt):
        use_case.run(state)

    saved = store.load(state.run_id)
    assert saved.statuses() == {
        "t1": TaskStatus.DEVELOPING,
        "t2": TaskStatus.DEVELOPING,
        "t3": TaskStatus.PENDING,
    }


def test_without_ticket_the_suffix_stem_is_the_run_token() -> None:
    flows = FakeFlowGateway(polls={T1: [pr("u1")], T2: [pr("u2")], T3: [pr("u3")]})
    use_case, store, _, _ = make(flows)

    use_case.run(planned_run(store, CONTRACT_FIRST, ticket=None))

    assert [a.agent_suffix for a in flows.armed] == ["021509t1", "021509t2", "021509t3"]


def test_a_run_without_plan_cannot_be_dispatched() -> None:
    use_case, store, _, _ = make(FakeFlowGateway())
    state = RunState.start(RunId.new(NOW, "x"), "/work/Acme", "x", None, NOW)
    store.create(state)

    with pytest.raises(ValueError, match="planning: nothing to dispatch"):
        use_case.run(state)
    with pytest.raises(ValueError, match="no plan"):
        use_case.run(state.advance(RunEvent.PLANNED, NOW))


def test_a_broken_notifier_never_stops_the_run() -> None:
    flows = FakeFlowGateway(polls={T1: [CAPPED], T2: [pr("u2")]})
    use_case, store, _, _ = make(flows, notifier=FakeNotifier(broken=True))

    assert use_case.run(planned_run(store, CONTRACT_FIRST)).phase is RunPhase.FAILED


def test_repository_trust_is_granted_only_to_the_trusted_repos() -> None:
    flows = FakeFlowGateway(polls={T1: [pr("u1")], T2: [pr("u2")], T3: [pr("u3")]})
    store, ticks = InMemoryRunStore(), ManualClock()
    settings = DispatchSettings(bases=BASES, trusted_repos=frozenset({"acme-be"}))
    use_case = DispatchRun(store, flows, FakeNotifier(), TickingClock(), ticks, settings=settings)

    use_case.run(planned_run(store, CONTRACT_FIRST))

    trusted = {request.key: request.trust_repository for request in flows.armed}
    assert trusted == {T1: True, T2: False, T3: True}


# --------------------------------------------------------------------------- #
# re-checking a failed run after a human decision (``resume`` on a FAILED run)
# --------------------------------------------------------------------------- #


def failed_on_a_capped_t1(
    flows: FakeFlowGateway,
) -> tuple[DispatchRun, InMemoryRunStore, FakeNotifier, RunState]:
    """t1 capped, t2 with a PR, t3 (stacked on t1) blocked: the run ended FAILED."""
    flows.polls = {T1: [CAPPED], T2: [pr("u2")]}
    use_case, store, _, notes = make(flows)
    failed = use_case.run(planned_run(store, CONTRACT_FIRST))
    assert failed.phase is RunPhase.FAILED
    return use_case, store, notes, failed


def test_a_capped_task_that_now_has_a_pr_reopens_the_run_and_unblocks_its_dependents() -> None:
    flows = FakeFlowGateway()
    use_case, store, _, failed = failed_on_a_capped_t1(flows)
    flows.polls[T1] = [pr("u1")]

    reopened = use_case.repoll(failed)

    assert reopened.phase is RunPhase.WAITING
    assert reopened.error is None
    assert reopened.statuses() == {
        "t1": TaskStatus.PR_OPEN,
        "t2": TaskStatus.PR_OPEN,
        "t3": TaskStatus.PENDING,
    }
    assert reopened.tasks["t1"].pr_url == "u1"
    assert store.load(failed.run_id) == reopened
    kinds = [(e.kind, dict(e.detail)) for e in store.events(failed.run_id)]
    assert ("repoll", {"rechecked": "t1", "moved": "t1"}) in kinds
    assert ("transition", {"from": "failed", "to": "waiting"}) in kinds
    assert ("task_status", {"task": "t3", "from": "blocked", "to": "pending"}) in kinds


def test_a_still_capped_task_leaves_the_run_failed_as_it_was() -> None:
    flows = FakeFlowGateway()
    use_case, store, notes, failed = failed_on_a_capped_t1(flows)
    sent = len(notes.sent)

    after = use_case.repoll(failed)

    assert after == failed
    assert store.load(failed.run_id) == failed
    assert len(notes.sent) == sent  # the human already knows
    assert store.events(failed.run_id)[-1].kind == "repoll"
    assert store.events(failed.run_id)[-1].detail["moved"] == "-"


def test_a_capped_flow_a_human_resumed_is_developing_again() -> None:
    flows = FakeFlowGateway()
    use_case, _, _, failed = failed_on_a_capped_t1(flows)
    flows.polls[T1] = [DEVELOPING]

    reopened = use_case.repoll(failed)

    assert reopened.phase is RunPhase.WAITING
    assert reopened.statuses()["t1"] is TaskStatus.DEVELOPING
    assert reopened.tasks["t1"].detail is None
    assert reopened.statuses()["t3"] is TaskStatus.PENDING


def test_a_failed_task_only_recovers_with_a_pr() -> None:
    """A failed arm may have left no flow at all: "no PR yet" proves nothing."""
    flows = FakeFlowGateway(
        arm_errors={T2: FlowGatewayError("herdr-flow arm: exit 5: herdr is not running")},
        polls={T1: [pr("u1")], T3: [pr("u3")]},
    )
    use_case, store, _, _ = make(flows)
    failed = use_case.run(planned_run(store, CONTRACT_FIRST))
    assert failed.statuses()["t2"] is TaskStatus.FAILED

    assert use_case.repoll(failed) == failed  # T2 polls as developing
    flows.polls[T2] = [pr("u2")]
    assert use_case.repoll(failed).statuses()["t2"] is TaskStatus.PR_OPEN


def test_a_poll_failure_while_re_checking_keeps_the_task_as_it_was() -> None:
    flows = FakeFlowGateway()
    use_case, _, _, failed = failed_on_a_capped_t1(flows)
    flows.polls[T1] = [FlowGatewayError("herdr-flow wait: exit 1: boom")]

    assert use_case.repoll(failed) == failed


def test_resume_re_checks_a_failed_run_and_dispatches_what_it_unblocked() -> None:
    flows = FakeFlowGateway()
    use_case, store, _, failed = failed_on_a_capped_t1(flows)
    flows.polls[T1] = [pr("u1")]
    flows.polls[T3] = [pr("u3")]

    handlers = {RunPhase.FAILED: RepollHandler(lambda: use_case)}
    outcome = ResumeRun(store, handlers).resume(failed.run_id)

    assert outcome.state.phase is RunPhase.INTEGRATING
    assert flows.armed[-1].key == T3
    assert flows.armed[-1].base == "acme-1-api"  # still stacked on t1


def test_resume_of_a_failed_run_where_nothing_moved_says_so() -> None:
    flows = FakeFlowGateway()
    use_case, store, _, failed = failed_on_a_capped_t1(flows)

    handlers = {RunPhase.FAILED: RepollHandler(lambda: use_case)}
    outcome = ResumeRun(store, handlers).resume(failed.run_id)

    assert outcome.state == failed
    assert "nothing changed" in outcome.message
    assert failed.error is not None
    assert failed.error in outcome.message


def test_a_run_that_failed_its_verification_has_nothing_to_re_check() -> None:
    _, store, _, _ = make(FakeFlowGateway())
    state = planned_run(store, CONTRACT_FIRST)
    records = {
        t: TaskRecord(TaskStatus.PR_OPEN, k) for t, k in (("t1", T1), ("t2", T2), ("t3", T3))
    }
    failed = state.with_tasks(records, NOW)
    for event in (RunEvent.DISPATCH_STARTED, RunEvent.DISPATCHED, RunEvent.FAILED):
        failed = failed.advance(event, NOW)
    store.save(failed)

    def never() -> DispatchRun:
        raise AssertionError("no dispatcher needed")

    handlers = {RunPhase.FAILED: RepollHandler(never)}
    with pytest.raises(NothingToResumeError, match="verify"):
        ResumeRun(store, handlers).resume(failed.run_id)


def rounds(store: InMemoryRunStore, run_id: RunId) -> list[dict[str, str]]:
    return [dict(e.detail) for e in store.events(run_id) if e.kind == "task_round"]


ONE_TASK = plan(task("t1", "acme-be", branch="acme-1-api"))


def test_each_correction_round_a_poll_sees_is_journaled_once_with_the_one_before() -> None:
    flows = FakeFlowGateway(
        polls={
            T1: [
                DEVELOPING,
                DEVELOPING,
                FlowStatus(FlowState.DEVELOPING, 1),
                FlowStatus(FlowState.DEVELOPING, 1),
                pr("u1", 2),
            ]
        }
    )
    use_case, store, _, _ = make(flows)
    state = planned_run(store, ONE_TASK)

    use_case.run(state)

    assert rounds(store, state.run_id) == [
        {"task": "t1", "round": "0", "from": "-", "state": "developing", "final": "no"},
        {"task": "t1", "round": "1", "from": "0", "state": "developing", "final": "no"},
        {"task": "t1", "round": "2", "from": "1", "state": "pr_open", "final": "yes"},
    ]


def test_a_task_that_needed_no_correction_still_records_round_zero_as_final() -> None:
    flows = FakeFlowGateway(polls={T1: [pr("u1", 0)]})
    use_case, store, _, _ = make(flows)
    state = planned_run(store, ONE_TASK)

    use_case.run(state)

    assert rounds(store, state.run_id) == [
        {"task": "t1", "round": "0", "from": "-", "state": "pr_open", "final": "yes"}
    ]


def test_a_cap_is_a_final_round_and_a_repoll_that_changes_nothing_adds_nothing() -> None:
    flows = FakeFlowGateway()
    use_case, store, _, failed = failed_on_a_capped_t1(flows)

    use_case.repoll(failed)

    capped = [r for r in rounds(store, failed.run_id) if r["task"] == "t1"]
    assert [(r["round"], r["state"], r["final"]) for r in capped] == [("3", "capped", "yes")]


def test_a_resumed_dispatcher_continues_from_the_journal_instead_of_repeating_it() -> None:
    flows = FakeFlowGateway(polls={T1: [FlowStatus(FlowState.DEVELOPING, 1)]})
    first, store, _, _ = make(flows, timeout_s=40)
    state = planned_run(store, ONE_TASK)
    with pytest.raises(DispatchTimeoutError):
        first.run(state)
    assert [r["round"] for r in rounds(store, state.run_id)] == ["1"]
    flows.polls[T1] = [FlowStatus(FlowState.DEVELOPING, 1), pr("u1", 1)]
    second = DispatchRun(
        store, flows, FakeNotifier(), TickingClock(), ManualClock(), settings=DispatchSettings()
    )

    second.run(store.load(state.run_id))

    assert [(r["round"], r["final"]) for r in rounds(store, state.run_id)] == [
        ("1", "no"),
        ("1", "yes"),
    ]


def test_a_capped_task_leaves_an_impossible_file_in_the_run_and_journals_it() -> None:
    flows = FakeFlowGateway(polls={T1: [CAPPED], T2: [pr("u2")]})
    use_case, store, _, _ = make(flows)
    state = planned_run(store, CONTRACT_FIRST)

    final = use_case.run(state)

    text = store.impossible[(final.run_id, "t1")]
    assert text.startswith(f"# IMPOSSIBLE: tarea t1 de la corrida {final.run_id}")
    assert "Do t1" in text
    assert "  - t1 works" in text
    assert f"/runs/{final.run_id}/tasks/t1.md" in text
    assert (final.run_id, "t2") not in store.impossible
    assert "impossible" in store.kinds(final.run_id)


def test_a_failing_impossible_write_does_not_change_the_runs_outcome() -> None:
    flows = FakeFlowGateway(polls={T1: [CAPPED], T2: [pr("u2")]})
    use_case, store, _, notes = make(flows)

    def broken(_run_id: RunId, _task_id: str, _text: str) -> str:
        raise OSError("disk full")

    store.write_impossible = broken  # type: ignore[method-assign]
    state = planned_run(store, CONTRACT_FIRST)

    final = use_case.run(state)

    assert final.phase is RunPhase.FAILED
    assert final.statuses()["t1"] is TaskStatus.CAPPED
    assert "impossible" not in store.kinds(final.run_id)
    assert any("capped" in title for title, _body in notes.sent)


def test_a_plan_that_turns_unreadable_at_the_cap_does_not_change_the_runs_outcome() -> None:
    flows = FakeFlowGateway(polls={T1: [CAPPED], T2: [pr("u2")]})
    use_case, store, _, notes = make(flows)
    state = planned_run(store, CONTRACT_FIRST)
    loaded = store.plans[state.run_id]
    reads = 0

    def corrupt_after_dispatch_starts(_run_id: RunId) -> Plan | None:
        nonlocal reads
        reads += 1
        if reads > 1:
            raise PlanFormatError("plan.json: invalid JSON")
        return loaded

    store.load_plan = corrupt_after_dispatch_starts  # type: ignore[method-assign]

    final = use_case.run(state)

    assert final.phase is RunPhase.FAILED
    assert final.statuses()["t1"] is TaskStatus.CAPPED
    assert "impossible" not in store.kinds(final.run_id)
    assert any("capped" in title for title, _body in notes.sent)

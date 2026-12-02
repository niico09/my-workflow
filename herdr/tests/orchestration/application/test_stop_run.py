"""StopRun: interrupt the herdr-orq holding a run, close its flows, keep it resumable
(or cancel it)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from support.orchestration_fakes import (
    FakeFlowGateway,
    FakeNotifier,
    FakeRunHolders,
    InMemoryRunStore,
    ManualClock,
    TickingClock,
)
from support.planning_fixtures import plan, task

from herdr_kit.orchestration.application.dispatch_run import DispatchRun, DispatchSettings
from herdr_kit.orchestration.application.ports import FlowGatewayError
from herdr_kit.orchestration.application.stop_run import HolderStillRunningError, StopRun
from herdr_kit.orchestration.domain.run import RunEvent, RunId, RunPhase, RunState, TaskRecord
from herdr_kit.orchestration.domain.schedule import TaskStatus

NOW = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)
PLAN = plan(
    task("t1", "acme-be", branch="acme-1-api"),
    task("t2", "acme-fe", branch="acme-1-screen"),
    task("t3", "acme-be", branch="acme-1-cache", depends_on=("t1",)),
)
BE, FE = "acme-be@acme-1-api", "acme-fe@acme-1-screen"


def waiting_run(store: InMemoryRunStore) -> RunState:
    state = RunState.start(RunId.new(NOW, "favoritos"), "/work/Acme", "favoritos", "ACME-1", NOW)
    store.create(state)
    store.save_plan(state.run_id, PLAN)
    records = {
        "t1": TaskRecord(TaskStatus.DEVELOPING, BE, "01t1", "main"),
        "t2": TaskRecord(TaskStatus.PR_OPEN, FE, "01t2", "development", "https://pr/2"),
        "t3": TaskRecord(TaskStatus.PENDING, "acme-be@acme-1-cache", "01t3"),
    }
    state = state.with_tasks(records, NOW)
    for event in (RunEvent.PLANNED, RunEvent.DISPATCH_STARTED, RunEvent.DISPATCHED):
        state = state.advance(event, NOW)
    store.save(state)
    return state


def make(
    holders: FakeRunHolders | None = None, flows: FakeFlowGateway | None = None
) -> tuple[StopRun, InMemoryRunStore, FakeFlowGateway, FakeRunHolders]:
    store, flows, holders = (
        InMemoryRunStore(),
        flows or FakeFlowGateway(),
        holders or FakeRunHolders(),
    )
    use_case = StopRun(store, flows, holders, TickingClock(), wait_s=30.0)
    return use_case, store, flows, holders


def test_down_closes_every_dispatched_flow_keeping_state_and_rearms_developing_tasks() -> None:
    use_case, store, flows, _ = make()
    state = waiting_run(store)

    outcome = use_case.stop(state.run_id, cancel=False)

    assert flows.downed == [(BE, True), (FE, True)]
    saved = store.load(state.run_id)
    assert saved.phase is RunPhase.WAITING
    assert saved.tasks["t1"].status is TaskStatus.ARMED
    assert saved.tasks["t2"].status is TaskStatus.PR_OPEN
    assert saved.tasks["t3"].status is TaskStatus.PENDING
    assert outcome.closed == (BE, FE)
    assert outcome.failed == ()
    assert store.kinds(state.run_id)[-1] == "stopped"


def test_a_live_holder_is_interrupted_and_awaited_before_anything_closes() -> None:
    order: list[str] = []
    holders = FakeRunHolders(on_exit=lambda: order.append("holder exited"))
    flows = FakeFlowGateway()
    use_case, store, flows, holders = make(holders, flows)
    state = waiting_run(store)
    holders.pids[str(state.run_id)] = 4242
    flows.on_arm = None
    original_down = flows.down

    def tracked_down(key: str, *, keep_state: bool) -> None:
        order.append(f"down {key}")
        original_down(key, keep_state=keep_state)

    flows.down = tracked_down  # type: ignore[method-assign]

    use_case.stop(state.run_id, cancel=False)

    assert holders.interrupted == [4242]
    assert holders.waited == [(4242, 30.0)]
    assert order == ["holder exited", f"down {BE}", f"down {FE}"]
    assert "holder_interrupted" in store.kinds(state.run_id)


def test_the_state_the_holder_saved_while_exiting_is_the_one_stopped() -> None:
    use_case, store, _, holders = make()
    state = waiting_run(store)
    holders.pids[str(state.run_id)] = 4242
    moved = dict(state.tasks)
    moved["t1"] = TaskRecord(TaskStatus.PR_OPEN, BE, "01t1", "main", "https://pr/1")
    holders.on_exit = lambda: store.save(state.with_tasks(moved, NOW))

    use_case.stop(state.run_id, cancel=False)

    assert store.load(state.run_id).tasks["t1"].status is TaskStatus.PR_OPEN


def test_a_holder_that_survives_the_wait_stops_everything_else() -> None:
    holders = FakeRunHolders(stubborn={4242})
    use_case, store, flows, holders = make(holders)
    state = waiting_run(store)
    holders.pids[str(state.run_id)] = 4242

    with pytest.raises(HolderStillRunningError, match="4242"):
        use_case.stop(state.run_id, cancel=False)

    assert flows.downed == []
    assert store.load(state.run_id) == state


def test_cancel_resets_the_flows_and_cancels_the_run() -> None:
    use_case, store, flows, _ = make()
    state = waiting_run(store)

    outcome = use_case.stop(state.run_id, cancel=True)

    assert flows.downed == [(BE, False), (FE, False)]
    saved = store.load(state.run_id)
    assert saved.phase is RunPhase.CANCELLED
    assert saved.tasks["t1"].status is TaskStatus.DEVELOPING
    assert outcome.state == saved


def test_cancel_also_ends_a_failed_run() -> None:
    use_case, store, _, _ = make()
    state = waiting_run(store)
    store.save(state.advance(RunEvent.FAILED, NOW))

    assert use_case.stop(state.run_id, cancel=True).state.phase is RunPhase.CANCELLED


def test_cancel_keeps_a_done_run_done() -> None:
    use_case, store, _, _ = make()
    state = waiting_run(store)
    done = state.advance(RunEvent.TASKS_READY, NOW).advance(RunEvent.INTEGRATED, NOW)
    store.save(done.advance(RunEvent.VERIFIED, NOW))

    assert use_case.stop(state.run_id, cancel=True).state.phase is RunPhase.DONE


def test_a_flow_that_fails_to_close_is_reported_and_the_others_still_close() -> None:
    flows = FakeFlowGateway(down_errors={BE: FlowGatewayError("herdr is not running")})
    use_case, store, flows, _ = make(flows=flows)
    state = waiting_run(store)

    outcome = use_case.stop(state.run_id, cancel=False)

    assert flows.downed == [(BE, True), (FE, True)]
    assert outcome.closed == (FE,)
    assert outcome.failed == (f"{BE}: herdr is not running",)


def test_the_plan_names_the_holder_and_the_flows_and_changes_nothing() -> None:
    use_case, store, flows, holders = make()
    state = waiting_run(store)
    holders.pids[str(state.run_id)] = 4242

    planned = use_case.plan(state.run_id, cancel=True)

    assert (planned.holder, planned.flow_keys, planned.cancel) == (4242, (BE, FE), True)
    assert holders.interrupted == []
    assert flows.downed == []
    assert store.load(state.run_id) == state


def test_resume_after_down_arms_the_stopped_flow_again() -> None:
    use_case, store, flows, _ = make()
    state = waiting_run(store)
    use_case.stop(state.run_id, cancel=False)
    settings = DispatchSettings(max_parallel=3, poll_s=30.0, timeout_s=None, bases={})
    dispatch = DispatchRun(
        store, flows, FakeNotifier(), TickingClock(), ManualClock(), settings=settings
    )

    resumed = dispatch.tick(store.load(state.run_id), PLAN)

    assert [r.key for r in flows.armed] == [BE]
    assert resumed.tasks["t1"].status is TaskStatus.DEVELOPING

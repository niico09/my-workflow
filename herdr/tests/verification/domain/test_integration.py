"""plan_integration: which worktrees a run's integration needs and what each merges."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from support.planning_fixtures import plan, task

from herdr_kit.orchestration.domain.run import RunEvent, RunId, RunState, TaskRecord
from herdr_kit.orchestration.domain.schedule import TaskStatus
from herdr_kit.verification.domain.integration import (
    DevRepo,
    IntegrationPlanError,
    TaskMerge,
    integration_branch,
    plan_integration,
)

NOW = datetime(2026, 11, 27, 2, 15, 9, tzinfo=UTC)
RUN_DIR = "/work/Acme/.herdr/runs/20261127-021509-favoritos"
BE = DevRepo("acme-be", "/work/Acme/Acme-be", "main", side="back")
FE = DevRepo("acme-fe", "/work/Acme/Acme-fe", "development", side="front", e2e=True)

# t3 stacks on t1 (same repo); t2 is the front
PLAN = plan(
    task("t1", "acme-be", branch="acme-1-api"),
    task("t2", "acme-fe", branch="acme-1-screen", depends_on=("t1",)),
    task("t3", "acme-be", branch="acme-1-cache", depends_on=("t1",)),
    task("t0", "acme-be", branch="acme-1-model"),
)


def integrating(*task_ids: str, status: TaskStatus = TaskStatus.PR_OPEN) -> RunState:
    state = RunState.start(RunId.new(NOW, "favoritos"), "/work/Acme", "favoritos", None, NOW)
    records = {t: TaskRecord(status, pr_url=f"https://gh/pull/{t}") for t in task_ids}
    state = state.with_tasks(records, NOW)
    for event in (
        RunEvent.PLANNED,
        RunEvent.DISPATCH_STARTED,
        RunEvent.DISPATCHED,
        RunEvent.TASKS_READY,
    ):
        state = state.advance(event, NOW)
    return state


def test_each_touched_repo_merges_its_branches_in_dependency_order() -> None:
    state = integrating("t0", "t1", "t2", "t3")

    plans = plan_integration(PLAN, state, RUN_DIR, (BE, FE))

    by_repo = {p.repo.key: p for p in plans}
    assert by_repo["acme-be"].merges == (
        TaskMerge("t1", "acme-1-api", "https://gh/pull/t1"),
        TaskMerge("t3", "acme-1-cache", "https://gh/pull/t3"),
        TaskMerge("t0", "acme-1-model", "https://gh/pull/t0"),
    )
    assert by_repo["acme-fe"].merges == (TaskMerge("t2", "acme-1-screen", "https://gh/pull/t2"),)
    assert by_repo["acme-be"].worktree == f"{RUN_DIR}/integ/acme-be"
    assert by_repo["acme-be"].branch == "integ/20261127-021509-favoritos"
    assert integration_branch(state.run_id) == "integ/20261127-021509-favoritos"


def test_an_untouched_dev_repo_gets_a_detached_worktree_at_its_base() -> None:
    only_back = plan(task("t1", "acme-be", branch="acme-1-api"))

    plans = plan_integration(only_back, integrating("t1"), RUN_DIR, (BE, FE))

    front = next(p for p in plans if p.repo.key == "acme-fe")
    assert front.branch is None
    assert front.merges == ()
    assert front.worktree == f"{RUN_DIR}/integ/acme-fe"


def test_integration_needs_every_task_with_an_open_pr() -> None:
    state = integrating("t0", "t1", "t2", "t3").with_tasks(
        {"t1": TaskRecord(TaskStatus.CAPPED)}, NOW
    )

    with pytest.raises(IntegrationPlanError, match="t1 is capped"):
        plan_integration(PLAN, state, RUN_DIR, (BE, FE))


def test_a_task_on_a_repo_without_checkout_is_refused() -> None:
    with pytest.raises(IntegrationPlanError, match="acme-fe"):
        plan_integration(PLAN, integrating("t0", "t1", "t2", "t3"), RUN_DIR, (BE,))

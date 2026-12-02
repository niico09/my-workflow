"""Integrating a task delivered as a stacked PR chain, on real throwaway repositories.

herdr-flow splits a large diff into a chain of PRs (``b``, ``b-part2`` on ``b``, ...);
the task's ``pr_url`` points at the top of the chain. Integration must merge that top
(which contains every lower part), fetched from ``origin`` even when the owner's
checkout never saw it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from support.git_repos import branch_with, git, init_repo, isolated_git
from support.planning_fixtures import plan, task
from support.verification_fakes import FakeGitHost, open_pr

from herdr_kit.adapters.git_workspace import GitCliWorkspace
from herdr_kit.orchestration.domain.run import RunEvent, RunId, RunState, TaskRecord
from herdr_kit.orchestration.domain.schedule import TaskStatus
from herdr_kit.verification.application.integrate import IntegrateRun
from herdr_kit.verification.application.ports import PrState
from herdr_kit.verification.domain.integration import DevRepo, plan_integration

if TYPE_CHECKING:
    from pathlib import Path

    from herdr_kit.planning.domain.plan import PlannedTask
    from herdr_kit.verification.domain.integration import IntegrationOutcome

__all__ = ["isolated_git"]
pytestmark = pytest.mark.usefixtures("isolated_git")

NOW = datetime(2026, 11, 27, 18, 44, 54, tzinfo=UTC)
PART1 = "acme-01-admin-activity-metrics-callable"
PART4 = f"{PART1}-part4"
TOP_URL = "https://github.com/acme/acme-be/pull/422"


def _stacked_origin(tmp_path: Path) -> tuple[Path, Path]:
    """A bare ``origin`` with a 4-part chain whose decisive change is only in part 4,
    and the owner's checkout, which has part 1 locally and never fetched parts 2-4."""
    seed = init_repo(tmp_path / "seed", {"index.ts": "export {};\n"})
    origin = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--bare", str(seed), str(origin))
    checkout = tmp_path / "Acme-be"
    git(tmp_path, "clone", "-q", str(origin), str(checkout))
    branch_with(checkout, PART1, "main", {"metrics/part1.ts": "1\n"})
    git(checkout, "push", "-q", "origin", PART1)
    dev = tmp_path / "dev"
    git(tmp_path, "clone", "-q", str(origin), str(dev))
    previous = f"origin/{PART1}"
    for n in (2, 3, 4):
        files = {f"metrics/part{n}.ts": f"{n}\n"}
        if n == 4:
            files["index.ts"] = "export { adminActivityMetrics } from './metrics';\n"
        branch_with(dev, f"{PART1}-part{n}", previous, files)
        previous = f"{PART1}-part{n}"
    git(dev, "push", "-q", "origin", *(f"{PART1}-part{n}" for n in (2, 3, 4)))
    return origin, checkout


def _state(records: dict[str, TaskRecord]) -> RunState:
    state = RunState.start(RunId.new(NOW, "metrics"), "/w/Acme", "metrics", None, NOW)
    state = state.with_tasks(records, NOW)
    for event in (
        RunEvent.PLANNED,
        RunEvent.DISPATCH_STARTED,
        RunEvent.DISPATCHED,
        RunEvent.TASKS_READY,
    ):
        state = state.advance(event, NOW)
    return state


def _integrate(
    tmp_path: Path,
    checkout: Path,
    records: dict[str, TaskRecord],
    host: FakeGitHost,
    *tasks: PlannedTask,
) -> IntegrationOutcome:
    repo = DevRepo("acme-be", str(checkout), "main", side="back")
    integrations = plan_integration(plan(*tasks), _state(records), str(tmp_path / "run"), (repo,))
    return IntegrateRun(GitCliWorkspace(), host).integrate(integrations)


def test_a_stacked_delivery_integrates_its_remote_only_stack_top(tmp_path: Path) -> None:
    _, checkout = _stacked_origin(tmp_path)
    host = FakeGitHost(heads={TOP_URL: open_pr(PART4, base=f"{PART1}-part3")})
    record = TaskRecord(TaskStatus.PR_OPEN, base="main", pr_url=TOP_URL)

    outcome = _integrate(
        tmp_path, checkout, {"t1": record}, host, task("t1", "acme-be", branch=PART1)
    )

    assert outcome.ok
    worktree = tmp_path / "run" / "integ" / "acme-be"
    assert "adminActivityMetrics" in (worktree / "index.ts").read_text()
    assert all((worktree / "metrics" / f"part{n}.ts").exists() for n in (1, 2, 3, 4))
    [merged] = outcome.merged
    assert merged.ref == f"origin/{PART4}"
    assert merged.stack_top


def test_a_dependent_stack_top_merges_after_its_parents_stack_top(tmp_path: Path) -> None:
    origin, checkout = _stacked_origin(tmp_path)
    dev = tmp_path / "dev"
    child = "acme-01-admin-activity-screen"
    branch_with(dev, child, PART4, {"metrics/screen.ts": "screen\n"})
    branch_with(dev, f"{child}-part2", child, {"index.ts": "export * from './screen';\n"})
    git(dev, "push", "-q", str(origin), child, f"{child}-part2")
    child_url = "https://github.com/acme/acme-be/pull/430"
    host = FakeGitHost(heads={TOP_URL: open_pr(PART4), child_url: open_pr(f"{child}-part2")})
    records = {
        "t2": TaskRecord(TaskStatus.PR_OPEN, base=PART1, pr_url=child_url),
        "t1": TaskRecord(TaskStatus.PR_OPEN, base="main", pr_url=TOP_URL),
    }

    outcome = _integrate(
        tmp_path,
        checkout,
        records,
        host,
        task("t2", "acme-be", branch=child, depends_on=("t1",)),
        task("t1", "acme-be", branch=PART1),
    )

    assert outcome.ok
    assert [t.ref for t in outcome.merged] == [f"origin/{PART4}", f"origin/{child}-part2"]
    worktree = tmp_path / "run" / "integ" / "acme-be"
    assert (worktree / "index.ts").read_text() == "export * from './screen';\n"
    assert (worktree / "metrics" / "part4.ts").exists()


def test_a_stack_top_gone_from_origin_refuses_instead_of_merging_part_one(
    tmp_path: Path,
) -> None:
    origin, checkout = _stacked_origin(tmp_path)
    git(origin, "branch", "-D", PART4)
    host = FakeGitHost(heads={TOP_URL: open_pr(PART4)})
    record = TaskRecord(TaskStatus.PR_OPEN, base="main", pr_url=TOP_URL)

    outcome = _integrate(
        tmp_path, checkout, {"t1": record}, host, task("t1", "acme-be", branch=PART1)
    )

    assert not outcome.ok
    assert outcome.refusal is not None
    assert f"could not fetch {PART4}" in outcome.refusal.reason
    worktree = tmp_path / "run" / "integ" / "acme-be"
    assert not (worktree / "metrics" / "part1.ts").exists()


def test_a_merged_pr_already_in_the_base_is_skipped(tmp_path: Path) -> None:
    origin, checkout = _stacked_origin(tmp_path)
    git(origin, "update-ref", "refs/heads/main", f"refs/heads/{PART4}")
    host = FakeGitHost(heads={TOP_URL: open_pr(PART4, state=PrState.MERGED)})
    record = TaskRecord(TaskStatus.PR_OPEN, base="main", pr_url=TOP_URL)

    outcome = _integrate(
        tmp_path, checkout, {"t1": record}, host, task("t1", "acme-be", branch=PART1)
    )

    assert outcome.ok
    assert outcome.merged == ()
    assert "skipped: PR" in outcome.notes[0]
    worktree = tmp_path / "run" / "integ" / "acme-be"
    assert "adminActivityMetrics" in (worktree / "index.ts").read_text()


def test_a_merged_pr_whose_head_was_deleted_on_origin_is_skipped_unfetched(
    tmp_path: Path,
) -> None:
    origin, checkout = _stacked_origin(tmp_path)
    git(origin, "update-ref", "refs/heads/main", f"refs/heads/{PART4}")
    git(origin, "branch", "-D", PART4)
    host = FakeGitHost(heads={TOP_URL: open_pr(PART4, state=PrState.MERGED)})
    record = TaskRecord(TaskStatus.PR_OPEN, base="main", pr_url=TOP_URL)

    outcome = _integrate(
        tmp_path, checkout, {"t1": record}, host, task("t1", "acme-be", branch=PART1)
    )

    assert outcome.ok
    assert outcome.merged == ()
    assert outcome.notes == (f"acme-be: task t1 skipped: PR {TOP_URL} is already merged into main",)
    assert git(checkout, "for-each-ref", f"refs/remotes/origin/{PART4}") == ""
    worktree = tmp_path / "run" / "integ" / "acme-be"
    assert "adminActivityMetrics" in (worktree / "index.ts").read_text()


def test_a_squash_merged_pr_is_skipped_although_its_head_is_not_an_ancestor(
    tmp_path: Path,
) -> None:
    origin, checkout = _stacked_origin(tmp_path)
    dev = tmp_path / "dev"
    git(dev, "fetch", "-q", "origin")
    git(dev, "checkout", "-q", "main")
    git(dev, "merge", "-q", "--squash", PART4)
    git(dev, "commit", "-q", "-m", "squash the metrics stack")
    git(dev, "push", "-q", "origin", "main")
    oid = git(origin, "rev-parse", PART4)
    host = FakeGitHost(heads={TOP_URL: open_pr(PART4, state=PrState.MERGED, oid=oid)})
    record = TaskRecord(TaskStatus.PR_OPEN, base="main", pr_url=TOP_URL)

    outcome = _integrate(
        tmp_path, checkout, {"t1": record}, host, task("t1", "acme-be", branch=PART1)
    )

    assert outcome.ok
    assert outcome.merged == ()
    assert "already merged into main" in outcome.notes[0]
    worktree = tmp_path / "run" / "integ" / "acme-be"
    assert "adminActivityMetrics" in (worktree / "index.ts").read_text()


def test_a_pr_merged_into_a_lower_part_the_base_lacks_is_refused(tmp_path: Path) -> None:
    origin, checkout = _stacked_origin(tmp_path)
    oid = git(origin, "rev-parse", PART4)
    git(origin, "update-ref", f"refs/heads/{PART1}-part3", oid)
    git(origin, "branch", "-D", PART4)
    part3 = f"{PART1}-part3"
    host = FakeGitHost(heads={TOP_URL: open_pr(PART4, base=part3, state=PrState.MERGED, oid=oid)})
    record = TaskRecord(TaskStatus.PR_OPEN, base="main", pr_url=TOP_URL)

    outcome = _integrate(
        tmp_path, checkout, {"t1": record}, host, task("t1", "acme-be", branch=PART1)
    )

    assert not outcome.ok
    assert outcome.refusal is not None
    assert outcome.refusal.reason == (
        f"PR {TOP_URL} of task t1 was merged into {part3}, not main, and main does not "
        f"contain its head {PART4} ({oid})"
    )


def test_a_pr_merged_into_a_lower_part_the_base_contains_is_skipped(tmp_path: Path) -> None:
    origin, checkout = _stacked_origin(tmp_path)
    oid = git(origin, "rev-parse", PART4)
    git(origin, "update-ref", "refs/heads/main", oid)
    git(origin, "branch", "-D", PART4)
    part3 = f"{PART1}-part3"
    host = FakeGitHost(heads={TOP_URL: open_pr(PART4, base=part3, state=PrState.MERGED, oid=oid)})
    record = TaskRecord(TaskStatus.PR_OPEN, base="main", pr_url=TOP_URL)

    outcome = _integrate(
        tmp_path, checkout, {"t1": record}, host, task("t1", "acme-be", branch=PART1)
    )

    assert outcome.ok
    assert outcome.merged == ()
    assert f"main already contains its head {PART4}" in outcome.notes[0]

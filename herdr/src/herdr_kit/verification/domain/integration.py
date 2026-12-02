"""The integration of a run: one local worktree per development repo, with every task
branch of that repo merged on top of its base.

Pure planning, no git: :func:`plan_integration` says where each worktree goes, which
local branch it gets and which tasks it merges, in dependency order (a stacked branch
after the branch it builds on). A task delivered through a PR is integrated from that
PR's head branch, resolved at integration time: herdr-flow may have split a large diff
into a chain of stacked PRs, and the recorded PR is the top of that chain, which
contains every lower part. A development repo no task touched still gets a
worktree, detached at its base, so the stack runs the whole product from integration
worktrees. The integration branch ``integ/<run-id>`` is local only: never pushed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from herdr_kit.orchestration.domain.schedule import TaskStatus
from herdr_kit.planning.domain.validation import topological_order

if TYPE_CHECKING:
    from collections.abc import Sequence

    from herdr_kit.orchestration.domain.run import RunId, RunState
    from herdr_kit.planning.domain.plan import Plan

INTEG_DIR = "integ"
"""Integration worktrees live in ``<run dir>/integ/<repo key>``."""


class IntegrationPlanError(Exception):
    """The run cannot be integrated (a task without an open PR, a repo without checkout)."""


@dataclass(frozen=True, slots=True)
class DevRepo:
    """A development repo of the parent, as integration and verification see it."""

    key: str
    """herdr-flow repo key, as plan tasks name it."""
    checkout: str
    """Absolute path of the repo's main checkout (worktrees are added from it)."""
    base: str
    """The branch task PRs target when they do not stack (integration starts there)."""
    side: str | None = None
    """``back``/``front``: which ``repos.<be|fe>`` entry of a QA manifest it is."""
    e2e: bool = False
    """It is a frontend whose agentic E2E runner the verification drives."""


@dataclass(frozen=True, slots=True)
class TaskMerge:
    """One task to merge: its branch and the PR it was delivered through."""

    task_id: str
    branch: str
    """The task's own branch (the first part of a stacked delivery)."""
    pr_url: str | None = None
    """The task's recorded PR (the top of a stacked chain); ``None`` merges ``branch``."""


@dataclass(frozen=True, slots=True)
class RepoIntegration:
    repo: DevRepo
    worktree: str
    branch: str | None
    """Local integration branch; ``None`` for a detached worktree (untouched repo)."""
    merges: tuple[TaskMerge, ...]
    """Tasks to merge, in dependency order."""


def integration_branch(run_id: RunId) -> str:
    return f"integ/{run_id}"


def plan_integration(
    plan: Plan, state: RunState, run_dir: str, repos: Sequence[DevRepo]
) -> tuple[RepoIntegration, ...]:
    """One :class:`RepoIntegration` per repo of ``repos``, in their order.

    Raises:
        IntegrationPlanError: a task has no open PR, or targets a repo not in ``repos``.
    """
    order = topological_order(plan)
    known = {repo.key for repo in repos}
    merges: dict[str, list[TaskMerge]] = {repo.key: [] for repo in repos}
    for task_id in order:
        task = plan.task(task_id)
        if task is None:
            continue
        record = state.tasks.get(task_id)
        status = record.status if record else TaskStatus.PENDING
        if status is not TaskStatus.PR_OPEN:
            raise IntegrationPlanError(
                f"run {state.run_id}: task {task_id} is {status.value}; integration needs "
                "every task with an open PR"
            )
        if task.repo not in known:
            raise IntegrationPlanError(
                f"run {state.run_id}: task {task_id} targets {task.repo!r}, which has no "
                "checkout to integrate from"
            )
        merges[task.repo].append(TaskMerge(task_id, task.branch, record.pr_url if record else None))
    root = PurePosixPath(run_dir) / INTEG_DIR
    return tuple(
        RepoIntegration(
            repo=repo,
            worktree=str(root / repo.key),
            branch=integration_branch(state.run_id) if merges[repo.key] else None,
            merges=tuple(merges[repo.key]),
        )
        for repo in repos
    )


@dataclass(frozen=True, slots=True)
class MergedTask:
    """What integration merged for one task, and where it came from."""

    task_id: str
    branch: str
    pr_url: str | None
    ref: str
    """The ref actually merged: ``origin/<PR head>``, or the task branch without a PR."""
    head_ref: str | None = None
    """The PR's head branch; ``None`` when the task had no PR."""

    @property
    def stack_top(self) -> bool:
        """The PR is the top of a stacked chain (its head is not the task's branch)."""
        return self.head_ref is not None and self.head_ref != self.branch


@dataclass(frozen=True, slots=True)
class IntegrationRefusal:
    """A task integration would not merge: its PR could not be resolved or fetched, or
    it is merged/closed without its head being in the base."""

    repo: str
    task_id: str
    pr_url: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class MergeConflict:
    repo: str
    branch: str
    """The task branch whose merge conflicted (and was aborted)."""
    files: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RepoResult:
    repo: str
    worktree: str
    base: str
    branch: str | None
    merged: tuple[MergedTask, ...]
    head: str | None
    """The worktree's commit once integrated; ``None`` when it never got that far."""


@dataclass(frozen=True, slots=True)
class IntegrationOutcome:
    repos: tuple[RepoResult, ...]
    conflict: MergeConflict | None = None
    notes: tuple[str, ...] = ()
    """Non-fatal events (a fetch that failed, so local refs were used)."""
    refusal: IntegrationRefusal | None = None

    @property
    def ok(self) -> bool:
        return self.conflict is None and self.refusal is None

    @property
    def merged(self) -> tuple[MergedTask, ...]:
        """Every task merged, across repos, in integration order."""
        return tuple(task for repo in self.repos for task in repo.merged)

    def worktree(self, key: str) -> str | None:
        return next((r.worktree for r in self.repos if r.repo == key), None)

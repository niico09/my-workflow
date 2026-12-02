"""The scheduler of a run: which planned tasks to dispatch next, and on which base.

Pure functions over a plan and the status of each of its tasks:

* a task is *ready* when every task it depends on has an open pull request
  (``PR_OPEN``); a contract-first plan lets back and front start together;
* tasks in flight (``ARMED``, ``DEVELOPING``) count against ``max_parallel``;
* a task stacks on the branch of its latest same-repo ancestor (in dependency order),
  so its PR builds on code that is not merged yet; without one it starts from its
  repo's base branch;
* ``CAPPED`` and ``FAILED`` tasks block every descendant (``BLOCKED``); independent
  tasks continue. Once a human got such a task going again (a PR, or developing), its
  blocked descendants become ``PENDING`` again (:func:`reopen_blocked`).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from herdr_kit.planning.domain.validation import topological_order

if TYPE_CHECKING:
    from collections.abc import Mapping

    from herdr_kit.planning.domain.plan import Plan


class TaskStatus(StrEnum):
    PENDING = "pending"
    ARMED = "armed"
    """``herdr-flow arm`` succeeded; the developer has not been seen working yet."""
    DEVELOPING = "developing"
    PR_OPEN = "pr_open"
    CAPPED = "capped"
    """The flow hit its round cap: a human decides."""
    FAILED = "failed"
    BLOCKED = "blocked"
    """A task it depends on is capped or failed."""


IN_FLIGHT = frozenset({TaskStatus.ARMED, TaskStatus.DEVELOPING})
FAILURES = frozenset({TaskStatus.CAPPED, TaskStatus.FAILED})
_BLOCKING = FAILURES | {TaskStatus.BLOCKED}


class RunOutcome(StrEnum):
    COMPLETE = "complete"
    """Every task has an open PR."""
    PROGRESSING = "progressing"
    STUCK = "stuck"
    """Nothing in flight, nothing left to dispatch, and not every PR is open."""


@dataclass(frozen=True, slots=True)
class Dispatch:
    task_id: str
    base: str | None
    """The branch the task's PR targets; ``None`` leaves it to herdr-flow's default."""


def next_dispatches(
    plan: Plan,
    statuses: Mapping[str, TaskStatus],
    max_parallel: int,
    *,
    bases: Mapping[str, str] | None = None,
) -> tuple[Dispatch, ...]:
    """The ready ``PENDING`` tasks to dispatch now, in dependency order, filling the
    free slots under ``max_parallel``. ``bases`` maps a repo to its base branch.

    Raises:
        ValueError: ``max_parallel`` is below 1.
    """
    if max_parallel < 1:
        raise ValueError(f"max_parallel must be >= 1, got {max_parallel}")
    order = topological_order(plan)
    free = max_parallel - sum(1 for s in statuses.values() if s in IN_FLIGHT)
    dispatches: list[Dispatch] = []
    for task_id in order:
        if len(dispatches) >= free:
            break
        task = plan.task(task_id)
        if task is None or statuses.get(task_id, TaskStatus.PENDING) is not TaskStatus.PENDING:
            continue
        if all(statuses.get(dep) is TaskStatus.PR_OPEN for dep in task.depends_on):
            dispatches.append(Dispatch(task_id, _base(plan, order, task_id, bases or {})))
    return tuple(dispatches)


def propagate_failures(plan: Plan, statuses: Mapping[str, TaskStatus]) -> dict[str, TaskStatus]:
    """``statuses`` with every pending descendant of a capped or failed task ``BLOCKED``."""
    result = dict(statuses)
    for task_id in topological_order(plan):
        task = plan.task(task_id)
        if task is None or result.get(task_id, TaskStatus.PENDING) is not TaskStatus.PENDING:
            continue
        if any(result.get(dep) in _BLOCKING for dep in task.depends_on):
            result[task_id] = TaskStatus.BLOCKED
    return result


def reopen_blocked(plan: Plan, statuses: Mapping[str, TaskStatus]) -> dict[str, TaskStatus]:
    """``statuses`` with every ``BLOCKED`` task none of whose dependencies is capped,
    failed or still blocked back to ``PENDING`` (in dependency order, so a chain of
    blocked tasks reopens at once)."""
    result = dict(statuses)
    for task_id in topological_order(plan):
        task = plan.task(task_id)
        if task is None or result.get(task_id) is not TaskStatus.BLOCKED:
            continue
        if not any(result.get(dep) in _BLOCKING for dep in task.depends_on):
            result[task_id] = TaskStatus.PENDING
    return result


def run_outcome(statuses: Mapping[str, TaskStatus]) -> RunOutcome:
    """Where the run stands, for statuses that already went through
    :func:`propagate_failures` (so every ``PENDING`` task can still be dispatched)."""
    if all(s is TaskStatus.PR_OPEN for s in statuses.values()):
        return RunOutcome.COMPLETE
    if any(s is TaskStatus.PENDING or s in IN_FLIGHT for s in statuses.values()):
        return RunOutcome.PROGRESSING
    return RunOutcome.STUCK


def _base(plan: Plan, order: tuple[str, ...], task_id: str, bases: Mapping[str, str]) -> str | None:
    task = plan.task(task_id)
    if task is None:
        return None
    ancestors = _ancestors(plan, task_id)
    same_repo = [
        ancestor
        for ancestor_id in order
        if ancestor_id in ancestors
        and (ancestor := plan.task(ancestor_id)) is not None
        and ancestor.repo == task.repo
    ]
    return same_repo[-1].branch if same_repo else bases.get(task.repo)


def _ancestors(plan: Plan, task_id: str) -> set[str]:
    seen: set[str] = set()
    task = plan.task(task_id)
    stack = list(task.depends_on) if task else []
    while stack:
        dep = stack.pop()
        if dep in seen:
            continue
        seen.add(dep)
        parent = plan.task(dep)
        if parent is not None:
            stack.extend(parent.depends_on)
    return seen

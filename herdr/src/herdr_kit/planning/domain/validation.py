"""The invariants a plan must hold before herdr-orq persists or dispatches it.

:func:`validate_plan` collects every violation instead of stopping at the first, so the
list can go back to the planner in one repair round. The rules:

* between 1 and :data:`MAX_TASKS` tasks, unique slug ids;
* every dependency names another existing task, and the graph is acyclic;
* every task targets a repo of the parent manifest that herdr-flow may drive
  (backend or frontend; never QA, e2e-only, library, infra or unknown);
* branch names are lowercase slugs without ``/``, unique per repo, at most
  :data:`~herdr_kit.planning.domain.naming.MAX_BRANCH` characters;
* each task's agent suffix (``<ticket number | run token><task id>``, see
  :mod:`~herdr_kit.planning.domain.naming`) is unique and short enough that the flow's
  agent names (``<worker>-<suffix>``, ``<gate>-<suffix>``) stay within herdr's limit,
  using herdr-flow's own resolution rule;
* two tasks of one repo whose ``touches`` overlap are ordered by a dependency path,
  so the scheduler never runs them in parallel.
"""

from __future__ import annotations

from itertools import combinations
from typing import TYPE_CHECKING

from herdr_kit.flow.domain.errors import FlowError
from herdr_kit.flow.domain.flow_key import FlowKey, resolve_agents
from herdr_kit.planning.domain.naming import MAX_BRANCH, agent_suffix, placeholder_stem
from herdr_kit.planning.domain.plan import MAX_TASKS, SLUG_RE

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from herdr_kit.planning.domain.plan import Plan, PlannedTask
    from herdr_kit.planning.domain.targets import RepoTarget


class PlanInvalid(Exception):  # noqa: N818 (the name describes the condition)
    """A plan breaks one or more invariants; :attr:`violations` lists them all."""

    def __init__(self, violations: tuple[str, ...]) -> None:
        super().__init__("; ".join(violations))
        self.violations = violations


def validate_plan(
    plan: Plan, targets: Mapping[str, RepoTarget], *, ticket: str | None = None
) -> Plan:
    """Return ``plan`` unchanged when it holds every invariant.

    ``ticket`` is the run's ticket: its number is the agent suffix stem. Without one the
    suffixes are checked with a full-length run token.

    Raises:
        PlanInvalid: with every violation found.
    """
    try:
        stem = placeholder_stem(ticket)
    except ValueError as exc:
        raise PlanInvalid((str(exc),)) from exc
    violations = [
        *_count(plan),
        *_ids(plan),
        *_dependencies(plan),
        *_cycle(plan),
        *_repos_and_branches(plan, targets, stem),
        *_overlaps(plan),
    ]
    if violations:
        raise PlanInvalid(tuple(violations))
    return plan


def topological_order(plan: Plan) -> tuple[str, ...]:
    """Task ids with every dependency before its dependents, ties in plan order.

    Tasks on a cycle (or depending on one) are left out; unknown dependencies are ignored.
    """
    ids = [t.id for t in plan.tasks]
    pending = {t.id: {d for d in t.depends_on if d in ids} for t in plan.tasks}
    order: list[str] = []
    while True:
        ready = next((i for i in ids if i in pending and not pending[i]), None)
        if ready is None:
            return tuple(order)
        order.append(ready)
        del pending[ready]
        for deps in pending.values():
            deps.discard(ready)


def _count(plan: Plan) -> Iterator[str]:
    if not plan.tasks:
        yield "the plan has no tasks"
    elif len(plan.tasks) > MAX_TASKS:
        yield f"the plan has {len(plan.tasks)} tasks; at most {MAX_TASKS} are allowed"


def _ids(plan: Plan) -> Iterator[str]:
    seen: set[str] = set()
    dashless: dict[str, str] = {}
    for task in plan.tasks:
        if not SLUG_RE.match(task.id):
            yield f"task id {task.id!r} is not a lowercase slug"
        if task.id in seen:
            yield f"task id {task.id!r} is used more than once"
            continue
        seen.add(task.id)
        other = dashless.setdefault(task.id.replace("-", ""), task.id)
        if other != task.id:
            yield (
                f"tasks {other!r} and {task.id!r} would get the same agent suffix "
                "(ids differ only by dashes)"
            )


def _dependencies(plan: Plan) -> Iterator[str]:
    ids = {t.id for t in plan.tasks}
    for task in plan.tasks:
        for dep in task.depends_on:
            if dep == task.id:
                yield f"task {task.id!r} depends on itself"
            elif dep not in ids:
                yield f"task {task.id!r} depends on unknown task {dep!r}"


def _cycle(plan: Plan) -> Iterator[str]:
    ordered = set(topological_order(plan))
    stuck = [t.id for t in plan.tasks if t.id not in ordered and t.id not in t.depends_on]
    if stuck:
        yield f"dependency cycle among tasks: {', '.join(sorted(stuck))}"


def _repos_and_branches(plan: Plan, targets: Mapping[str, RepoTarget], stem: str) -> Iterator[str]:
    registrable = sorted(k for k, t in targets.items() if t.registrable)
    owner: dict[tuple[str, str], str] = {}
    for task in plan.tasks:
        target = targets.get(task.repo)
        if target is None:
            yield (
                f"task {task.id!r}: repo {task.repo!r} is not in the parent manifest "
                f"(registrable repos: {', '.join(registrable)})"
            )
            continue
        if not target.registrable:
            kinds = "+".join(k.value for k in target.kinds)
            yield (
                f"task {task.id!r}: repo {task.repo!r} is {kinds}, not a development repo "
                "herdr-flow can drive"
            )
            continue
        yield from _branch(task)
        yield from _suffix(task, target, stem)
        previous = owner.setdefault((task.repo, task.branch), task.id)
        if previous != task.id:
            yield (
                f"tasks {previous!r} and {task.id!r} use the same branch {task.branch!r} "
                f"in repo {task.repo!r}"
            )


def _branch(task: PlannedTask) -> Iterator[str]:
    if "/" in task.branch:
        yield f"task {task.id!r}: branch {task.branch!r} must not contain '/'"
    elif not SLUG_RE.match(task.branch):
        yield f"task {task.id!r}: branch {task.branch!r} is not a lowercase slug"
    elif len(task.branch) > MAX_BRANCH:
        yield (
            f"task {task.id!r}: branch is {len(task.branch)} characters; at most {MAX_BRANCH} "
            "are allowed"
        )


def _suffix(task: PlannedTask, target: RepoTarget, stem: str) -> Iterator[str]:
    if not SLUG_RE.match(task.id):
        return  # already reported as a bad id
    try:
        resolve_agents(
            FlowKey.parse(target.key),
            target.worker,
            dict(target.gates),
            agent_suffix(stem, task.id),
        )
    except FlowError as exc:
        yield f"task {task.id!r}: {exc}"


def _overlaps(plan: Plan) -> Iterator[str]:
    reach = _reachability(plan)
    for first, second in combinations(plan.tasks, 2):
        if first.repo != second.repo:
            continue
        if second.id in reach[first.id] or first.id in reach[second.id]:
            continue
        shared = _overlap(first.touches, second.touches)
        if shared is not None:
            yield (
                f"tasks {first.id!r} and {second.id!r} both touch {shared!r} in repo "
                f"{first.repo!r} but neither depends on the other; order them with depends_on"
            )


def _reachability(plan: Plan) -> dict[str, set[str]]:
    """``id -> every task it depends on``, directly or transitively."""
    direct = {t.id: set(t.depends_on) for t in plan.tasks}
    reach: dict[str, set[str]] = {}
    for task_id, deps in direct.items():
        seen: set[str] = set()
        stack = list(deps)
        while stack:
            dep = stack.pop()
            if dep not in seen:
                seen.add(dep)
                stack.extend(direct.get(dep, ()))
        reach[task_id] = seen
    return reach


def _normalized(touch: str) -> str:
    path = touch.strip()
    while path.startswith("./"):
        path = path[2:]
    path = path.strip("/")
    return "" if path == "." else path


def _overlap(left: tuple[str, ...], right: tuple[str, ...]) -> str | None:
    """The shorter of the first two overlapping touches (``.`` for the repo root)."""
    for a in map(_normalized, left):
        for b in map(_normalized, right):
            shorter, longer = sorted((a, b), key=len)
            if shorter in {"", longer} or longer.startswith(f"{shorter}/"):
                return shorter or "."
    return None

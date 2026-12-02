"""The pure scheduler: which tasks to dispatch next, on which base, and when a run ends."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from support.planning_fixtures import plan, task

from herdr_kit.orchestration.domain.schedule import (
    Dispatch,
    RunOutcome,
    TaskStatus,
    next_dispatches,
    propagate_failures,
    reopen_blocked,
    run_outcome,
)

if TYPE_CHECKING:
    from herdr_kit.planning.domain.plan import Plan, PlannedTask

P = TaskStatus.PENDING
OPEN = TaskStatus.PR_OPEN
BASES = {"acme-be": "main", "acme-fe": "develop"}

CONTRACT_FIRST = plan(
    task("t1", "acme-be", branch="acme-1-api"),
    task("t2", "acme-fe", branch="acme-1-screen"),
    task("t3", "acme-be", branch="acme-1-cache", depends_on=("t1",)),
)


def statuses(**by_id: TaskStatus) -> dict[str, TaskStatus]:
    return dict(by_id)


def test_independent_tasks_are_dispatched_in_plan_order_on_their_repo_base() -> None:
    dispatches = next_dispatches(CONTRACT_FIRST, statuses(t1=P, t2=P, t3=P), 3, bases=BASES)

    assert dispatches == (Dispatch("t1", "main"), Dispatch("t2", "develop"))


def test_max_parallel_counts_tasks_in_flight() -> None:
    current = statuses(t1=TaskStatus.DEVELOPING, t2=P, t3=P)

    assert next_dispatches(CONTRACT_FIRST, current, 1, bases=BASES) == ()
    assert next_dispatches(CONTRACT_FIRST, current, 2, bases=BASES) == (Dispatch("t2", "develop"),)


def test_a_task_waits_until_its_dependencies_have_a_pr() -> None:
    current = statuses(t1=TaskStatus.ARMED, t2=OPEN, t3=P)

    assert next_dispatches(CONTRACT_FIRST, current, 3, bases=BASES) == ()


def test_a_same_repo_dependency_stacks_the_branch_on_it() -> None:
    current = statuses(t1=OPEN, t2=OPEN, t3=P)

    assert next_dispatches(CONTRACT_FIRST, current, 3, bases=BASES) == (
        Dispatch("t3", "acme-1-api"),
    )


def test_the_latest_same_repo_ancestor_in_dependency_order_is_the_base() -> None:
    chain = plan(
        task("a", "acme-be", branch="br-a"),
        task("b", "acme-fe", branch="br-b", depends_on=("a",)),
        task("c", "acme-be", branch="br-c", depends_on=("a",)),
        task("d", "acme-be", branch="br-d", depends_on=("b", "c")),
    )

    current = statuses(a=OPEN, b=OPEN, c=OPEN, d=P)

    assert next_dispatches(chain, current, 1, bases=BASES) == (Dispatch("d", "br-c"),)


def test_a_transitive_same_repo_ancestor_stacks_too() -> None:
    chain = plan(
        task("a", "acme-be", branch="br-a"),
        task("b", "acme-fe", branch="br-b", depends_on=("a",)),
        task("c", "acme-be", branch="br-c", depends_on=("b",)),
    )

    current = statuses(a=OPEN, b=OPEN, c=P)

    assert next_dispatches(chain, current, 1, bases=BASES) == (Dispatch("c", "br-a"),)


def test_a_repo_without_known_base_leaves_it_to_herdr_flow() -> None:
    assert next_dispatches(CONTRACT_FIRST, statuses(t1=P, t2=P, t3=P), 1) == (Dispatch("t1", None),)


def test_max_parallel_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_parallel"):
        next_dispatches(CONTRACT_FIRST, statuses(t1=P, t2=P, t3=P), 0)


@pytest.mark.parametrize("failure", [TaskStatus.CAPPED, TaskStatus.FAILED])
def test_failures_block_every_descendant_and_nothing_else(failure: TaskStatus) -> None:
    chain = plan(
        task("a"),
        task("b", depends_on=("a",)),
        task("c", depends_on=("b",)),
        task("d", "acme-fe"),
    )

    blocked = propagate_failures(chain, statuses(a=failure, b=P, c=P, d=P))

    assert blocked == statuses(a=failure, b=TaskStatus.BLOCKED, c=TaskStatus.BLOCKED, d=P)


def test_blocked_tasks_are_never_dispatched() -> None:
    current = statuses(t1=TaskStatus.FAILED, t2=P, t3=TaskStatus.BLOCKED)

    assert next_dispatches(CONTRACT_FIRST, current, 3, bases=BASES) == (Dispatch("t2", "develop"),)


B = TaskStatus.BLOCKED
CHAIN = plan(task("a"), task("b", depends_on=("a",)), task("c", depends_on=("b",)))
DIAMOND = plan(task("a"), task("b"), task("c", depends_on=("a", "b")))


@pytest.mark.parametrize(
    ("candidate", "current", "expected"),
    [
        pytest.param(CHAIN, statuses(a=OPEN, b=B, c=B), statuses(a=OPEN, b=P, c=P), id="pr"),
        pytest.param(
            CHAIN,
            statuses(a=TaskStatus.DEVELOPING, b=B, c=B),
            statuses(a=TaskStatus.DEVELOPING, b=P, c=P),
            id="developing-again",
        ),
        pytest.param(
            CHAIN,
            statuses(a=TaskStatus.CAPPED, b=B, c=B),
            statuses(a=TaskStatus.CAPPED, b=B, c=B),
            id="still-capped",
        ),
        pytest.param(
            DIAMOND,
            statuses(a=OPEN, b=TaskStatus.FAILED, c=B),
            statuses(a=OPEN, b=TaskStatus.FAILED, c=B),
            id="one-blocker-left",
        ),
    ],
)
def test_reopen_blocked_releases_tasks_whose_blockers_recovered(
    candidate: Plan, current: dict[str, TaskStatus], expected: dict[str, TaskStatus]
) -> None:
    assert reopen_blocked(candidate, current) == expected


@pytest.mark.parametrize(
    ("current", "outcome"),
    [
        (statuses(t1=OPEN, t2=OPEN, t3=OPEN), RunOutcome.COMPLETE),
        (statuses(t1=OPEN, t2=TaskStatus.DEVELOPING, t3=P), RunOutcome.PROGRESSING),
        (statuses(t1=OPEN, t2=OPEN, t3=P), RunOutcome.PROGRESSING),
        (statuses(t1=TaskStatus.CAPPED, t2=OPEN, t3=TaskStatus.BLOCKED), RunOutcome.STUCK),
        (statuses(t1=OPEN, t2=TaskStatus.FAILED, t3=OPEN), RunOutcome.STUCK),
    ],
)
def test_run_outcome(current: dict[str, TaskStatus], outcome: RunOutcome) -> None:
    assert run_outcome(current) is outcome


# --------------------------------------------------------------------------- #
# properties over simulated runs
# --------------------------------------------------------------------------- #


@st.composite
def plans(draw: st.DrawFn) -> Plan:
    count = draw(st.integers(min_value=1, max_value=8))
    tasks: list[PlannedTask] = []
    for index in range(count):
        earlier = [f"t{i}" for i in range(index)]
        deps = draw(st.lists(st.sampled_from(earlier), unique=True)) if earlier else []
        repo = draw(st.sampled_from(["acme-be", "acme-fe"]))
        tasks.append(task(f"t{index}", repo, branch=f"b{index}", depends_on=tuple(deps)))
    return plan(*tasks)


OUTCOMES = st.sampled_from(
    [TaskStatus.PR_OPEN, TaskStatus.PR_OPEN, TaskStatus.CAPPED, TaskStatus.FAILED]
)


@settings(max_examples=150, deadline=None)
@given(candidate=plans(), max_parallel=st.integers(min_value=1, max_value=4), data=st.data())
def test_a_simulated_run_respects_every_scheduling_invariant(
    candidate: Plan, max_parallel: int, data: st.DataObject
) -> None:
    current = {t.id: TaskStatus.PENDING for t in candidate.tasks}
    dispatched: set[str] = set()
    for _tick in range(100):
        current = propagate_failures(candidate, current)
        if run_outcome(current) is not RunOutcome.PROGRESSING:
            break
        batch = next_dispatches(candidate, current, max_parallel, bases=BASES)
        in_flight = [
            i for i, s in current.items() if s in {TaskStatus.ARMED, TaskStatus.DEVELOPING}
        ]
        assert len(in_flight) + len(batch) <= max_parallel
        for dispatch in batch:
            planned = candidate.task(dispatch.task_id)
            assert planned is not None
            assert all(current[d] is TaskStatus.PR_OPEN for d in planned.depends_on)
            assert current[dispatch.task_id] is TaskStatus.PENDING
            assert dispatch.task_id not in dispatched
            dispatched.add(dispatch.task_id)
            current[dispatch.task_id] = TaskStatus.ARMED
        for task_id in in_flight:  # armed -> developing -> a terminal state
            developing = current[task_id] is TaskStatus.DEVELOPING
            current[task_id] = data.draw(OUTCOMES) if developing else TaskStatus.DEVELOPING
    else:
        pytest.fail("the simulated run never ended")
    assert run_outcome(current) is not RunOutcome.PROGRESSING


UNBLOCKED = st.sampled_from([s for s in TaskStatus if s is not TaskStatus.BLOCKED])


@settings(max_examples=150, deadline=None)
@given(candidate=plans(), data=st.data())
def test_reopening_without_any_recovery_changes_nothing(
    candidate: Plan, data: st.DataObject
) -> None:
    """A task blocked by a capped/failed ancestor stays blocked while it still is."""
    drawn = {t.id: data.draw(UNBLOCKED) for t in candidate.tasks}
    current = propagate_failures(candidate, drawn)

    assert reopen_blocked(candidate, current) == current


@settings(max_examples=150, deadline=None)
@given(candidate=plans(), data=st.data())
def test_once_every_failure_has_a_pr_nothing_stays_blocked(
    candidate: Plan, data: st.DataObject
) -> None:
    drawn = {t.id: data.draw(UNBLOCKED) for t in candidate.tasks}
    blocked = propagate_failures(candidate, drawn)
    recovered = {
        k: OPEN if v in {TaskStatus.CAPPED, TaskStatus.FAILED} else v for k, v in blocked.items()
    }

    assert TaskStatus.BLOCKED not in reopen_blocked(candidate, recovered).values()

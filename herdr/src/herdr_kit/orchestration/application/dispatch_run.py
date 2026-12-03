"""``DispatchRun``: arm a planned run's tasks as herdr-flow flows and wait for their PRs.

A single-threaded tick loop. Every tick:

1. re-arms tasks left ``ARMED`` (an arm whose outcome was never recorded: herdr-flow
   refusing because the agents are alive means it did happen) and polls the
   ``DEVELOPING`` ones: PR open -> ``PR_OPEN``; capped -> ``CAPPED``; a herdr-flow
   failure -> ``FAILED``; the last two notify the human;
2. blocks the descendants of capped and failed tasks;
3. arms the tasks the scheduler says are ready, each on its stacked base, with the
   run's ``tasks/<id>.md`` as task file and a short agent suffix. A task is persisted
   ``ARMED`` before herdr-flow is called, so an interruption leaves it to step 1;
4. moves the run ``DISPATCHING`` -> ``WAITING`` once nothing is pending, ->
   ``INTEGRATING`` once every task has an open PR, -> ``FAILED`` when stuck;
5. persists the state (and journals every change).

:meth:`DispatchRun.repoll` re-checks a ``FAILED`` run once, after a human decided on
its capped or failed tasks: a task whose flow now has a PR (or, for a capped one, is
developing again) moves on, its blocked descendants become ``PENDING`` and the run goes
back to ``WAITING`` for :meth:`DispatchRun.run`; when nothing moved the run is left as
it was. Either way the re-check is journaled.

Between ticks it sleeps on the injected clock. An optional overall timeout raises
:class:`DispatchTimeoutError` with the run left resumable; so does a Ctrl-C, since
every change is already persisted.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from herdr_kit.orchestration.application.ports import (
    ArmRequest,
    FlowAlreadyArmedError,
    FlowGatewayError,
    FlowState,
)
from herdr_kit.orchestration.domain.impossible import render_task_impossible
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.orchestration.domain.run import RunEvent, RunPhase, TaskRecord
from herdr_kit.orchestration.domain.schedule import (
    FAILURES,
    RunOutcome,
    TaskStatus,
    next_dispatches,
    propagate_failures,
    reopen_blocked,
    run_outcome,
)
from herdr_kit.planning.domain.naming import agent_suffix, suffix_stem
from herdr_kit.planning.domain.plan import PlanFormatError
from herdr_kit.shared.ports.herdr import HerdrError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from herdr_kit.orchestration.application.ports import FlowGateway, FlowStatus, RunStore
    from herdr_kit.orchestration.domain.run import RunId, RunState
    from herdr_kit.planning.domain.plan import Plan
    from herdr_kit.shared.ports.clock import Clock, WallClock
    from herdr_kit.shared.ports.herdr import Notifier

_log = logging.getLogger(__name__)
DEFAULT_MAX_PARALLEL = 3
DEFAULT_POLL_S = 30.0
DISPATCHABLE = frozenset({RunPhase.PLANNED, RunPhase.DISPATCHING, RunPhase.WAITING})


class DispatchTimeoutError(Exception):
    """The overall timeout expired; the run is persisted and resumable."""

    def __init__(self, run_id: RunId, timeout_s: float) -> None:
        super().__init__(f"run {run_id}: tasks still open after {timeout_s:g}s")
        self.run_id = run_id


@dataclass(frozen=True, slots=True)
class DispatchSettings:
    max_parallel: int = DEFAULT_MAX_PARALLEL
    poll_s: float = DEFAULT_POLL_S
    timeout_s: float | None = None
    """Give up (resumably) after this long; ``None`` waits until the run ends."""
    bases: Mapping[str, str] = field(default_factory=dict[str, str])
    """``repo key -> base branch`` for tasks that do not stack on another task."""
    trusted_repos: frozenset[str] = frozenset()
    """Repo keys whose flows are armed with ``--trust-repository`` (opt-in)."""

    def __post_init__(self) -> None:
        if self.max_parallel < 1:
            raise ValueError(f"max_parallel must be >= 1, got {self.max_parallel}")
        if self.poll_s <= 0:
            raise ValueError(f"poll interval must be > 0, got {self.poll_s}")
        if self.timeout_s is not None and self.timeout_s < 0:
            raise ValueError(f"timeout must be >= 0, got {self.timeout_s}")


@dataclass(frozen=True, slots=True)
class _SeenRound:
    number: int
    final: bool


class DispatchRun:
    def __init__(  # noqa: PLR0913 (ports and settings of one use case)
        self,
        store: RunStore,
        flows: FlowGateway,
        notifier: Notifier,
        wall: WallClock,
        clock: Clock,
        *,
        settings: DispatchSettings,
    ) -> None:
        self._store = store
        self._flows = flows
        self._notifier = notifier
        self._wall = wall
        self._clock = clock
        self._settings = settings
        self._rounds: dict[tuple[RunId, str], _SeenRound] = {}

    def run(self, state: RunState) -> RunState:
        """Dispatch ``state`` and wait until it is ``INTEGRATING`` or ``FAILED``.

        Raises:
            ValueError: the run is not in a dispatchable phase or has no plan.
            DispatchTimeoutError: the overall timeout expired (run left resumable).
        """
        if state.phase not in DISPATCHABLE:
            raise ValueError(f"run {state.run_id} is {state.phase.value}: nothing to dispatch")
        plan = self._store.load_plan(state.run_id)
        if plan is None:
            raise ValueError(f"run {state.run_id} has no plan to dispatch")
        state = self._begin(state, plan)
        start = self._clock.monotonic()
        timeout = self._settings.timeout_s
        while True:
            state = self.tick(state, plan)
            if state.phase not in DISPATCHABLE:
                return state
            elapsed = self._clock.monotonic() - start
            if timeout is not None and elapsed >= timeout:
                raise DispatchTimeoutError(state.run_id, timeout)
            delay = self._settings.poll_s
            if timeout is not None:
                delay = min(delay, timeout - elapsed)
            self._clock.sleep(delay)

    def repoll(self, state: RunState) -> RunState:
        """Poll a ``FAILED`` run's capped and failed tasks once; reopen it if one moved.

        Never notifies: the human already knows, and is the one who acted.

        Raises:
            IllegalTransition: the run is not ``FAILED`` or has no capped/failed task.
            ValueError: the run has no plan.
        """
        reopened = state.repoll(self._wall.now())  # checks the run before any poll
        plan = self._store.load_plan(state.run_id)
        if plan is None:
            raise ValueError(f"run {state.run_id} has no plan to dispatch")
        records = dict(state.tasks)
        rechecked = sorted(t for t, r in state.tasks.items() if r.status in FAILURES)
        for task_id in rechecked:
            records[task_id] = self._recheck(state, task_id, state.tasks[task_id])
        moved = [t for t in rechecked if records[t].status is not state.tasks[t].status]
        self._journal(
            state, "repoll", {"rechecked": ", ".join(rechecked), "moved": ", ".join(moved) or "-"}
        )
        if not moved:
            return state
        statuses = reopen_blocked(plan, {t: r.status for t, r in records.items()})
        for task_id, status in statuses.items():
            if status is not records[task_id].status:
                records[task_id] = _with(records[task_id], status)
        for task_id, record in records.items():
            self._changed(state, task_id, state.tasks[task_id], record)
        self._journal_transition(state, reopened)
        return self._save(reopened.with_tasks(records, self._wall.now()))

    def tick(self, state: RunState, plan: Plan) -> RunState:
        """One pass: refresh in-flight tasks, block, dispatch, advance, persist."""
        records = dict(state.tasks)
        for task_id, record in state.tasks.items():
            if record.status is TaskStatus.ARMED:
                records[task_id] = self._arm(state, task_id, record, resumed=True)
            elif record.status is TaskStatus.DEVELOPING:
                records[task_id] = self._poll(state, task_id, record)
            self._changed(state, task_id, record, records[task_id])
        state = self._blocked(state, plan, records)
        bases = self._settings.bases
        statuses = {task_id: r.status for task_id, r in records.items()}
        for dispatch in next_dispatches(plan, statuses, self._settings.max_parallel, bases=bases):
            before = records[dispatch.task_id]
            armed = TaskRecord(
                TaskStatus.ARMED, before.flow_key, before.agent_suffix, dispatch.base
            )
            records[dispatch.task_id] = armed
            self._changed(state, dispatch.task_id, before, armed)
            state = self._save(state.with_tasks(records, self._wall.now()))
            records[dispatch.task_id] = self._arm(state, dispatch.task_id, armed, resumed=False)
            self._changed(state, dispatch.task_id, armed, records[dispatch.task_id])
        return self._save(self._advance(state.with_tasks(records, self._wall.now())))

    # -- steps --------------------------------------------------------------- #

    def _begin(self, state: RunState, plan: Plan) -> RunState:
        if not state.tasks:
            stem = suffix_stem(state.ticket, state.run_id.token)
            records = {
                t.id: TaskRecord(
                    flow_key=f"{t.repo}@{t.branch}", agent_suffix=agent_suffix(stem, t.id)
                )
                for t in plan.tasks
            }
            state = state.with_tasks(records, self._wall.now())
        if state.phase is RunPhase.PLANNED:
            state = self._transition(state, RunEvent.DISPATCH_STARTED)
        return self._save(state)

    def _arm(
        self, state: RunState, task_id: str, record: TaskRecord, *, resumed: bool
    ) -> TaskRecord:
        request = ArmRequest(
            key=record.flow_key or "",
            task_file=self._store.task_file(state.run_id, task_id),
            base=record.base,
            agent_suffix=record.agent_suffix or "",
            trust_repository=_repo_of(record) in self._settings.trusted_repos,
        )
        try:
            self._flows.arm(request)
        except FlowAlreadyArmedError as exc:
            if not resumed:
                return self._failed(state, task_id, record, str(exc))
        except FlowGatewayError as exc:
            return self._failed(state, task_id, record, str(exc))
        return _with(record, TaskStatus.DEVELOPING)

    def _poll(self, state: RunState, task_id: str, record: TaskRecord) -> TaskRecord:
        try:
            status = self._flows.poll(record.flow_key or "")
        except FlowGatewayError as exc:
            return self._failed(state, task_id, record, str(exc))
        self._note_round(state, task_id, status)
        match status.state:
            case FlowState.PR_OPEN:
                return _with(record, TaskStatus.PR_OPEN, pr_url=status.pr_url)
            case FlowState.CAPPED:
                detail = f"round cap reached (round {status.round}): a human decides"
                self._notify(f"herdr-orq: task {task_id} capped", f"{record.flow_key}: {detail}")
                self._write_impossible(state, task_id, record, status.round)
                return _with(record, TaskStatus.CAPPED, detail=detail)
            case FlowState.DEVELOPING:
                return record

    def _recheck(self, state: RunState, task_id: str, record: TaskRecord) -> TaskRecord:
        """A capped or failed task after one poll. A failed task only recovers with a PR:
        its arm may have failed before any flow existed, which also polls as developing."""
        try:
            status = self._flows.poll(record.flow_key or "")
        except FlowGatewayError as exc:
            _log.warning("herdr-orq: could not re-check %s: %s", record.flow_key, exc)
            return record
        self._note_round(state, task_id, status)
        match status.state:
            case FlowState.PR_OPEN:
                return _with(record, TaskStatus.PR_OPEN, pr_url=status.pr_url)
            case FlowState.DEVELOPING if record.status is TaskStatus.CAPPED:
                return _with(record, TaskStatus.DEVELOPING)
            case _:
                return record

    def _note_round(self, state: RunState, task_id: str, status: FlowStatus) -> None:
        """Journal the flow's correction round when it moved, and once more when the flow
        ends (PR open or capped) so a task that needed none is on record as round 0.

        herdr-flow's ``wait --json`` gives the round number and nothing about why it was
        sent (the gates' findings stay in the flow's own inbox), so no reason is recorded.
        """
        key = (state.run_id, task_id)
        seen = self._rounds.get(key) or self._journaled_round(state, task_id)
        final = status.state is not FlowState.DEVELOPING
        if seen is not None and seen.number == status.round and (seen.final or not final):
            self._rounds[key] = seen
            return
        previous = str(seen.number) if seen else "-"
        self._journal(
            state,
            "task_round",
            {
                "task": task_id,
                "round": str(status.round),
                "from": previous,
                "state": status.state.value,
                "final": "yes" if final else "no",
            },
        )
        self._rounds[key] = _SeenRound(status.round, final)

    def _journaled_round(self, state: RunState, task_id: str) -> _SeenRound | None:
        """The last ``task_round`` the journal has for the task (a resumed run's start)."""
        seen: _SeenRound | None = None
        for entry in self._store.events(state.run_id):
            if entry.kind == "task_round" and entry.detail.get("task") == task_id:
                number = entry.detail.get("round", "")
                if number.isdigit():
                    seen = _SeenRound(int(number), entry.detail.get("final") == "yes")
        return seen

    def _failed(self, state: RunState, task_id: str, record: TaskRecord, error: str) -> TaskRecord:
        self._notify(f"herdr-orq: task {task_id} failed", f"run {state.run_id}: {error}")
        return _with(record, TaskStatus.FAILED, detail=error)

    def _blocked(self, state: RunState, plan: Plan, records: dict[str, TaskRecord]) -> RunState:
        statuses = {task_id: r.status for task_id, r in records.items()}
        for task_id, status in propagate_failures(plan, statuses).items():
            before = records[task_id]
            if status is not before.status:
                failed = [
                    d for d in _deps(plan, task_id) if statuses.get(d) is not TaskStatus.PR_OPEN
                ]
                records[task_id] = _with(before, status, detail=f"blocked by {', '.join(failed)}")
                self._changed(state, task_id, before, records[task_id])
        return state

    def _advance(self, state: RunState) -> RunState:
        statuses = state.statuses()
        outcome = run_outcome(statuses)
        if outcome is RunOutcome.STUCK:
            ended = sorted(t for t, s in statuses.items() if s in FAILURES)
            error = f"tasks capped or failed: {', '.join(ended)}"
            self._notify(f"herdr-orq: run {state.run_id} failed", error)
            return self._transition(state.with_error(error, self._wall.now()), RunEvent.FAILED)
        nothing_pending = all(s is not TaskStatus.PENDING for s in statuses.values())
        if state.phase is RunPhase.DISPATCHING and nothing_pending:
            state = self._transition(state, RunEvent.DISPATCHED)
        if outcome is RunOutcome.COMPLETE and state.phase is RunPhase.WAITING:
            state = self._transition(state, RunEvent.TASKS_READY)
        return state

    # -- persistence and side channels ---------------------------------------- #

    def _transition(self, state: RunState, event: RunEvent) -> RunState:
        advanced = state.advance(event, self._wall.now())
        self._journal_transition(state, advanced)
        return advanced

    def _journal_transition(self, before: RunState, after: RunState) -> None:
        self._journal(before, "transition", {"from": before.phase, "to": after.phase})

    def _changed(
        self, state: RunState, task_id: str, before: TaskRecord, after: TaskRecord
    ) -> None:
        if before.status is after.status:
            return
        detail = {"task": task_id, "from": before.status, "to": after.status}
        if after.pr_url:
            detail["pr_url"] = after.pr_url
        if after.detail and after.status is not before.status:
            detail["detail"] = after.detail
        self._journal(state, "task_status", detail)

    def _write_impossible(
        self, state: RunState, task_id: str, record: TaskRecord, round_number: int
    ) -> None:
        """Leave ``runs/<id>/IMPOSSIBLE/<task>.md`` for a capped task; never fails the run."""
        try:
            plan = self._store.load_plan(state.run_id)
            text = render_task_impossible(
                run_id=str(state.run_id),
                task_id=task_id,
                task=plan.task(task_id) if plan else None,
                flow_key=record.flow_key or "",
                round_number=round_number,
                task_file=self._store.task_file(state.run_id, task_id),
                at=self._wall.now().isoformat(),
            )
            path = self._store.write_impossible(state.run_id, task_id, text)
        except (OSError, PlanFormatError) as exc:
            _log.warning("herdr-orq: could not write IMPOSSIBLE for %s: %s", task_id, exc)
            return
        self._journal(state, "impossible", {"task": task_id, "path": path})

    def _journal(self, state: RunState, kind: str, detail: dict[str, str]) -> None:
        entry = JournalEntry(self._wall.now().isoformat(), kind, detail)
        self._store.append_event(state.run_id, entry)

    def _save(self, state: RunState) -> RunState:
        self._store.save(state)
        return state

    def _notify(self, title: str, body: str) -> None:
        try:
            self._notifier.notify(title, body)
        except (HerdrError, OSError) as exc:
            _log.warning("herdr-orq: could not notify %r: %s", title, exc)


def _with(
    record: TaskRecord, status: TaskStatus, *, pr_url: str | None = None, detail: str | None = None
) -> TaskRecord:
    return TaskRecord(status, record.flow_key, record.agent_suffix, record.base, pr_url, detail)


def _repo_of(record: TaskRecord) -> str:
    return (record.flow_key or "").partition("@")[0]


def _deps(plan: Plan, task_id: str) -> tuple[str, ...]:
    task = plan.task(task_id)
    return task.depends_on if task else ()

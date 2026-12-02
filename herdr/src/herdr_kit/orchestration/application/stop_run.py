"""StopRun: stop a whole orchestration, as ``herdr-flow down`` stops one flow.

1. When a herdr-orq process holds the run, interrupt it (SIGINT, as Ctrl-C) and wait
   for it to exit: its own cleanup saves the run, stops the QA stack and removes the env
   files. If it outlives the wait, nothing else is touched.
2. Close the flow of every task that was ever armed (``herdr-flow down``). By default the
   flows keep their round and inbox, and developing tasks go back to ``ARMED`` so
   ``herdr-orq resume`` arms them again. A flow that fails to close is reported; the
   others still close.
3. ``cancel`` resets the flows instead and ends the run as ``CANCELLED`` (a ``DONE`` run
   keeps its phase).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from herdr_kit.orchestration.application.ports import FlowGatewayError
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.orchestration.domain.run import TRANSITIONS, RunEvent, TaskRecord
from herdr_kit.orchestration.domain.schedule import TaskStatus

if TYPE_CHECKING:
    from herdr_kit.orchestration.application.ports import FlowGateway, RunHolders, RunStore
    from herdr_kit.orchestration.domain.run import RunId, RunPhase, RunState
    from herdr_kit.shared.ports.clock import WallClock

NEVER_ARMED = frozenset({TaskStatus.PENDING, TaskStatus.BLOCKED})
"""Tasks whose flow was never armed: nothing to close."""


class HolderStillRunningError(Exception):
    """The herdr-orq holding the run did not exit after the interrupt."""

    def __init__(self, run_id: RunId, pid: int, waited_s: float) -> None:
        super().__init__(
            f"run {run_id}: herdr-orq (pid {pid}) still running {waited_s:g}s after the "
            "interrupt; nothing else was closed"
        )
        self.run_id = run_id
        self.pid = pid


@dataclass(frozen=True, slots=True)
class StopPlan:
    run_id: RunId
    phase: RunPhase
    holder: int | None
    """The pid of the herdr-orq working on the run, if one is alive."""
    flow_keys: tuple[str, ...]
    cancel: bool


@dataclass(frozen=True, slots=True)
class StopOutcome:
    plan: StopPlan
    state: RunState
    closed: tuple[str, ...]
    failed: tuple[str, ...]
    """``"<flow key>: <reason>"`` for each flow that could not be closed."""


class StopRun:
    def __init__(
        self,
        store: RunStore,
        flows: FlowGateway,
        holders: RunHolders,
        wall: WallClock,
        *,
        wait_s: float,
    ) -> None:
        self._store = store
        self._flows = flows
        self._holders = holders
        self._wall = wall
        self._wait_s = wait_s

    def plan(self, run_id: RunId, *, cancel: bool) -> StopPlan:
        """What :meth:`stop` would do; changes nothing. Raises ``RunNotFoundError``."""
        state = self._store.load(run_id)
        return StopPlan(run_id, state.phase, self._holders.holder(run_id), _keys(state), cancel)

    def stop(self, run_id: RunId, *, cancel: bool) -> StopOutcome:
        """Raises:
        RunNotFoundError: no such run.
        HolderStillRunningError: the holder outlived the wait (nothing else touched).
        """
        plan = self.plan(run_id, cancel=cancel)
        if plan.holder is not None:
            self._interrupt(plan)
        state = self._store.load(run_id)  # what the holder saved on its way out
        closed: list[str] = []
        failed: list[str] = []
        for key in _keys(state):
            try:
                self._flows.down(key, keep_state=not cancel)
            except FlowGatewayError as exc:
                failed.append(f"{key}: {exc}")
            else:
                closed.append(key)
        state = self._settle(state, cancel=cancel)
        self._journal(
            run_id,
            "stopped",
            {
                "cancel": "yes" if cancel else "no",
                "closed": ", ".join(closed) or "-",
                "failed": "; ".join(failed) or "-",
            },
        )
        return StopOutcome(plan, state, tuple(closed), tuple(failed))

    def _interrupt(self, plan: StopPlan) -> None:
        pid = plan.holder
        assert pid is not None  # noqa: S101 (checked by the caller)
        self._holders.interrupt(pid)
        if not self._holders.wait_gone(pid, self._wait_s):
            raise HolderStillRunningError(plan.run_id, pid, self._wait_s)
        self._journal(plan.run_id, "holder_interrupted", {"pid": str(pid)})

    def _settle(self, state: RunState, *, cancel: bool) -> RunState:
        """Cancel the run, or put its developing tasks back to ``ARMED`` for resume."""
        if cancel:
            if (state.phase, RunEvent.CANCELLED) in TRANSITIONS:
                cancelled = state.advance(RunEvent.CANCELLED, self._wall.now())
                self._journal(
                    state.run_id,
                    "transition",
                    {"from": state.phase.value, "to": cancelled.phase.value},
                )
                state = cancelled
        else:
            records = {
                task_id: _rearmed(record) if record.status is TaskStatus.DEVELOPING else record
                for task_id, record in state.tasks.items()
            }
            state = state.with_tasks(records, self._wall.now())
        self._store.save(state)
        return state

    def _journal(self, run_id: RunId, kind: str, detail: dict[str, str]) -> None:
        self._store.append_event(run_id, JournalEntry(self._wall.now().isoformat(), kind, detail))


def _keys(state: RunState) -> tuple[str, ...]:
    return tuple(
        record.flow_key
        for _, record in sorted(state.tasks.items())
        if record.flow_key and record.status not in NEVER_ARMED
    )


def _rearmed(record: TaskRecord) -> TaskRecord:
    return TaskRecord(TaskStatus.ARMED, record.flow_key, record.agent_suffix, record.base)

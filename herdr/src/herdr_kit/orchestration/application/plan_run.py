"""``PlanRun``: create a run, plan it and persist every step, so it can be resumed.

A run is created only once the request is known to be plannable (manifest present,
ticket valid). A planning failure after that leaves the run in ``PLANNING`` with the
error recorded, which is exactly what ``resume`` re-plans.

Backend fallback is the runner's job; this use case only makes it visible: the switch
is saved in the run state, journaled, and announced through the herdr notifier on a
best-effort basis (a notification failure is logged, never fatal). A resumed run that
fell back before starts on the fallback backend directly.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol

from herdr_kit.flow.domain.errors import ConfigError
from herdr_kit.orchestration.domain.journal import JournalEntry, agent_call_detail
from herdr_kit.orchestration.domain.run import RunEvent, RunId, RunPhase, RunState
from herdr_kit.planning.application.plan_task import (
    MAX_ATTEMPTS,
    PlanningError,
    PlanRejectedError,
    PlanRequest,
)
from herdr_kit.shared.ports.agent_runner import AgentRunnerError
from herdr_kit.shared.ports.herdr import HerdrError
from herdr_kit.shared.recording_runner import RecordingRunner

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from herdr_kit.orchestration.application.ports import RunStore
    from herdr_kit.planning.application.plan_task import PlanOutcome, PlanTask, PreparedPlanning
    from herdr_kit.shared.agent_fallback import BackendSwitch
    from herdr_kit.shared.ports.agent_runner import AgentResult, AgentRunner
    from herdr_kit.shared.ports.clock import WallClock
    from herdr_kit.shared.ports.herdr import Notifier

_log = logging.getLogger(__name__)
_PLANNING_FAILURES = (PlanningError, AgentRunnerError, ConfigError)


class RunnerFactory(Protocol):
    def __call__(
        self, on_switch: Callable[[BackendSwitch], None], *, fallback_active: bool
    ) -> AgentRunner:
        """A runner for one planning step; ``fallback_active`` starts it on the fallback."""
        ...


class RunPlanningError(Exception):
    """Planning a created run failed; the run stays in ``PLANNING`` with the error."""

    def __init__(self, run_id: RunId, cause: Exception) -> None:
        super().__init__(f"run {run_id}: planning failed: {cause}")
        self.run_id = run_id


class PlanRun:
    def __init__(  # noqa: PLR0913 (ports and settings of one use case)
        self,
        store: RunStore,
        planner: PlanTask,
        runners: RunnerFactory,
        notifier: Notifier,
        clock: WallClock,
        *,
        parent_dir: str,
    ) -> None:
        self._store = store
        self._planner = planner
        self._runners = runners
        self._notifier = notifier
        self._clock = clock
        self._parent_dir = parent_dir

    def start(self, task: str, *, ticket: str | None, explore: bool) -> RunState:
        """Create a run for ``task`` and plan it.

        Raises:
            ManifestMissingError, InvalidTicketError, ConfigError: before any run exists.
            RunPlanningError: the run exists, in ``PLANNING``, with the error recorded.
        """
        prepared = self._planner.prepare(PlanRequest(task, ticket, explore))
        now = self._clock.now()
        state = RunState.start(
            RunId.new(now, task), self._parent_dir, task, ticket, now, explore=explore
        )
        self._store.create(state)
        return self._plan(state, prepared)

    def replan(self, state: RunState) -> RunState:
        """Plan a run left in ``PLANNING`` again, against the parent as it is now.

        Raises:
            ValueError: the run is not in ``PLANNING``.
            RunPlanningError: planning failed again (recorded in the run).
        """
        if state.phase is not RunPhase.PLANNING:
            raise ValueError(f"run {state.run_id} is {state.phase.value}, not planning")
        request = PlanRequest(state.task, state.ticket, state.explore)
        try:
            prepared = self._planner.prepare(request)
        except _PLANNING_FAILURES as exc:
            raise self._failed(state.run_id, exc) from exc
        return self._plan(state, prepared)

    def _plan(self, state: RunState, prepared: PreparedPlanning) -> RunState:
        run_id = state.run_id
        runner = RecordingRunner(
            self._runners(
                lambda switch: self._record_switch(run_id, switch),
                fallback_active=state.fallback_activated_at is not None,
            ),
            lambda result: self._record_call(run_id, result),
        )
        try:
            outcome = self._planner.run(prepared, runner)
        except _PLANNING_FAILURES as exc:
            raise self._failed(run_id, exc) from exc
        plan_file = self._store.save_plan(run_id, outcome.plan)
        now = self._clock.now()
        current = self._store.load(run_id)
        planned = current.with_plan(plan_file, outcome.backend, now).advance(RunEvent.PLANNED, now)
        self._store.save(planned)
        attempts = {"attempts": str(outcome.attempts), "backend": outcome.backend}
        self._journal(run_id, now, "plan_attempts", {**attempts, "repaired": _yes_no(outcome)})
        self._journal(run_id, now, "transition", {"from": current.phase, "to": planned.phase})
        return planned

    def _failed(self, run_id: RunId, exc: Exception) -> RunPlanningError:
        now = self._clock.now()
        self._store.save(self._store.load(run_id).with_error(str(exc), now))
        detail = {"error": str(exc)}
        if isinstance(exc, PlanRejectedError):
            detail["attempts"] = str(MAX_ATTEMPTS)  # both answers were invalid
        self._journal(run_id, now, "planning_failed", detail)
        return RunPlanningError(run_id, exc)

    def _record_call(self, run_id: RunId, result: AgentResult) -> None:
        self._journal(
            run_id,
            self._clock.now(),
            "agent_call",
            agent_call_detail("planner", result, self._planner.harness_id),
        )

    def _record_switch(self, run_id: RunId, switch: BackendSwitch) -> None:
        now = self._clock.now()
        self._store.save(self._store.load(run_id).with_fallback(switch.to_backend, now))
        detail = {"from": switch.from_backend, "to": switch.to_backend, "reason": switch.reason}
        self._journal(run_id, now, "backend_switch", detail)
        try:
            self._notifier.notify(
                f"herdr-orq: run {run_id} switched to {switch.to_backend}",
                f"{switch.from_backend} hit a quota ({switch.reason}); "
                f"continuing with {switch.to_backend} for the rest of the run",
            )
        except (HerdrError, OSError) as exc:
            _log.warning("herdr-orq: could not notify the backend switch: %s", exc)

    def _journal(self, run_id: RunId, at: datetime, kind: str, detail: dict[str, str]) -> None:
        self._store.append_event(run_id, JournalEntry(at.isoformat(), kind, detail))


def _yes_no(outcome: PlanOutcome) -> str:
    return "yes" if outcome.attempts > 1 else "no"

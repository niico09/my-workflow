"""``ResumeRun``: continue a run from the phase it was left in.

Each resumable phase has its own :class:`PhaseHandler`, looked up in a registry, so a
new phase is supported by registering a handler instead of growing a conditional.
:func:`default_handlers`: ``PLANNING`` re-plans; ``PLANNED``, ``DISPATCHING`` and
``WAITING`` dispatch, wait and go on to verification; ``INTEGRATING`` and
``VERIFYING`` verify; ``FAILED`` re-checks capped and failed tasks once (a human may
have decided on them) and, when one moved, dispatches and verifies like ``WAITING``.
The verifier is a port: orchestration never imports the verification feature, the
composition root hands its use case in.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from herdr_kit.orchestration.domain.run import RunPhase

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from herdr_kit.orchestration.application.plan_run import PlanRun
    from herdr_kit.orchestration.application.ports import RunStore
    from herdr_kit.orchestration.domain.run import RunId, RunState


class NothingToResumeError(Exception):
    """The run's phase has no resume step (finished, failed, cancelled...)."""


@dataclass(frozen=True, slots=True)
class ResumeOutcome:
    state: RunState
    message: str


class PhaseHandler(Protocol):
    def resume(self, state: RunState) -> ResumeOutcome:
        """Continue ``state`` from its phase; raise what the step raises."""
        ...


class ResumeRun:
    def __init__(self, store: RunStore, handlers: Mapping[RunPhase, PhaseHandler]) -> None:
        self._store = store
        self._handlers = handlers

    def resume(self, run_id: RunId) -> ResumeOutcome:
        """Raises :class:`NothingToResumeError` for a phase without handler, and
        ``RunNotFoundError`` for an unknown run."""
        state = self._store.load(run_id)
        handler = self._handlers.get(state.phase)
        if handler is None:
            raise NothingToResumeError(f"run {run_id} is {state.phase.value}: nothing to resume")
        return handler.resume(state)


class ReplanHandler:
    """``PLANNING``: the run was interrupted or planning failed; plan it again."""

    def __init__(self, plan_run: PlanRun) -> None:
        self._plan_run = plan_run

    def resume(self, state: RunState) -> ResumeOutcome:
        planned = self._plan_run.replan(state)
        return ResumeOutcome(planned, f"run {state.run_id} planned with {planned.backend}")


class Dispatcher(Protocol):
    def run(self, state: RunState) -> RunState:
        """Dispatch ``state`` and wait until it integrates or fails."""
        ...


class RecoverableDispatcher(Dispatcher, Protocol):
    def repoll(self, state: RunState) -> RunState:
        """Re-check a failed run's capped/failed tasks; ``WAITING`` when one moved."""
        ...


class Verifier(Protocol):
    def run(self, state: RunState) -> RunState:
        """Integrate and verify ``state``; return it ``DONE`` or ``FAILED``."""
        ...


class DispatchHandler:
    """``PLANNED``/``DISPATCHING``/``WAITING``: arm what is left, wait for the PRs, then
    verify (when a verifier is given).

    The dispatcher and the verifier are built only when needed: they need herdr (a
    workspace, the herdr-flow script) and tools that re-planning does not.
    """

    def __init__(
        self, dispatcher: Callable[[], Dispatcher], verifier: Callable[[], Verifier] | None = None
    ) -> None:
        self._dispatcher = dispatcher
        self._verifier = verifier

    def resume(self, state: RunState) -> ResumeOutcome:
        ended = self._dispatcher().run(state)
        if ended.phase is RunPhase.INTEGRATING and self._verifier is not None:
            return VerificationHandler(self._verifier).resume(ended)
        if ended.phase is RunPhase.INTEGRATING:
            return ResumeOutcome(ended, f"run {state.run_id}: every task has an open PR")
        return ResumeOutcome(ended, f"run {state.run_id} {ended.phase.value}: {ended.error}")


class VerificationHandler:
    """``INTEGRATING``/``VERIFYING``: integrate the PRs and verify them end to end."""

    def __init__(self, verifier: Callable[[], Verifier]) -> None:
        self._verifier = verifier

    def resume(self, state: RunState) -> ResumeOutcome:
        ended = self._verifier().run(state)
        message = f"run {state.run_id} {ended.phase.value}"
        return ResumeOutcome(ended, f"{message}: {ended.error}" if ended.error else message)


class RepollHandler:
    """``FAILED`` with capped or failed tasks: re-check them once, then go on like
    ``WAITING`` when one moved. A run that failed its verification has nothing here."""

    def __init__(
        self,
        dispatcher: Callable[[], RecoverableDispatcher],
        verifier: Callable[[], Verifier] | None = None,
    ) -> None:
        self._dispatcher = dispatcher
        self._verifier = verifier

    def resume(self, state: RunState) -> ResumeOutcome:
        if not state.has_failed_tasks():
            raise NothingToResumeError(
                f"run {state.run_id} failed with every PR open: verify it again with "
                f"`herdr-orq verify {state.run_id}`"
            )
        dispatcher = self._dispatcher()
        reopened = dispatcher.repoll(state)
        if reopened.phase is RunPhase.FAILED:
            return ResumeOutcome(
                reopened, f"run {state.run_id} failed: nothing changed: {reopened.error}"
            )
        return DispatchHandler(lambda: dispatcher, self._verifier).resume(reopened)


def default_handlers(
    plan_run: PlanRun,
    dispatcher: Callable[[], RecoverableDispatcher],
    verifier: Callable[[], Verifier],
) -> dict[RunPhase, PhaseHandler]:
    dispatching = DispatchHandler(dispatcher, verifier)
    verifying = VerificationHandler(verifier)
    return {
        RunPhase.PLANNING: ReplanHandler(plan_run),
        RunPhase.PLANNED: dispatching,
        RunPhase.DISPATCHING: dispatching,
        RunPhase.WAITING: dispatching,
        RunPhase.INTEGRATING: verifying,
        RunPhase.VERIFYING: verifying,
        RunPhase.FAILED: RepollHandler(dispatcher, verifier),
    }

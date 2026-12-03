"""Block until a flow reaches a milestone (``herdr-flow wait``).

Read-only: the waiter only polls the flow state store; the watcher keeps driving the
flow. It returns as soon as the target is reached, the cap makes it unreachable, or
the timeout expires, and never sleeps past the deadline.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from herdr_kit.flow.domain.errors import InvalidWaitError
from herdr_kit.flow.domain.progress import FlowSnapshot, WaitState, WaitTarget, evaluate

if TYPE_CHECKING:
    from herdr_kit.shared.ports.clock import Clock
    from herdr_kit.shared.ports.flow_state import FlowProgress


@dataclass(frozen=True, slots=True)
class WaitRequest:
    """What to wait for on which flow, and for how long.

    ``timeout_s`` ``None`` waits forever; ``0`` checks once.
    """

    key: str
    target: WaitTarget
    gates: tuple[str, ...]
    max_rounds: int
    timeout_s: float | None
    poll_s: float

    def __post_init__(self) -> None:
        if self.timeout_s is not None and self.timeout_s < 0:
            raise InvalidWaitError(f"--timeout must be >= 0, got {self.timeout_s}")
        if self.poll_s <= 0:
            raise InvalidWaitError(f"--poll must be > 0, got {self.poll_s}")


@dataclass(frozen=True, slots=True)
class WaitResult:
    key: str
    target: WaitTarget
    state: WaitState
    round: int
    max_rounds: int
    pr_url: str | None
    elapsed_s: float
    delivery_issue: str | None = None


class FlowWaiter:
    """Polls one flow's progress on a clock until a :class:`WaitRequest` resolves."""

    def __init__(self, progress: FlowProgress, clock: Clock) -> None:
        self._progress = progress
        self._clock = clock

    def snapshot(self, gates: tuple[str, ...], max_rounds: int) -> FlowSnapshot:
        """Read the flow's current state; verdicts are those for the processed diff."""
        processed = self._progress.processed_hash()
        verdicts = tuple(
            (role, self._progress.verdict(role, processed) if processed else None) for role in gates
        )
        return FlowSnapshot(
            round=self._progress.round(),
            reviewed_round=self._progress.reviewed_round(),
            max_rounds=max_rounds,
            pending=self._progress.pending_count(),
            pr_url=self._progress.pr_url(),
            awaiting_pr=self._progress.awaiting_pr(),
            processed_hash=processed,
            verdicts=verdicts,
            delivery_issue=self._progress.delivery_issue(),
        )

    def wait(self, request: WaitRequest) -> WaitResult:
        start = self._clock.monotonic()
        while True:
            snapshot = self.snapshot(request.gates, request.max_rounds)
            elapsed = self._clock.monotonic() - start
            state = evaluate(snapshot, request.target)
            if state is None and request.timeout_s is not None and elapsed >= request.timeout_s:
                state = WaitState.TIMEOUT
            if state is not None:
                return WaitResult(
                    key=request.key,
                    target=request.target,
                    state=state,
                    round=snapshot.round,
                    max_rounds=snapshot.max_rounds,
                    pr_url=snapshot.pr_url,
                    elapsed_s=elapsed,
                    delivery_issue=snapshot.delivery_issue,
                )
            delay = request.poll_s
            if request.timeout_s is not None:
                delay = min(delay, request.timeout_s - elapsed)
            self._clock.sleep(delay)

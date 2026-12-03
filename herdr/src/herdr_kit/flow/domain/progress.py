"""Where a flow stands, and whether that is what a waiter is waiting for.

Three milestones a caller (an orchestrator, a script) can wait on:

* ``pr``: the flow's pull request is known, no delivery is still pending and the PR
  passed the delivery checks (open, card key in its title);
* ``approved``: every configured gate passed the last processed diff and the inbox
  is empty (a repo without gates is approved once a diff was processed);
* ``capped``: the final round was reviewed and still has findings, so the relay has
  stopped and a human must decide. ``round`` alone is not enough: a drain bumps it
  before it prompts the developer, so ``round == max_rounds`` with findings in the
  inbox also describes the drain *to* the final round, whose review is still to come.

While waiting for ``pr`` or ``approved``, reaching the cap is terminal: the flow will
not get there on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class WaitTarget(StrEnum):
    PR = "pr"
    APPROVED = "approved"
    CAPPED = "capped"


class WaitState(StrEnum):
    REACHED = "reached"
    CAPPED = "capped"
    TIMEOUT = "timeout"


@dataclass(frozen=True, slots=True)
class FlowSnapshot:
    """One consistent-enough read of a flow's state."""

    round: int
    reviewed_round: int
    """Last round the gates finished reviewing; ``-1`` when none was."""
    max_rounds: int
    pending: int
    pr_url: str | None
    awaiting_pr: bool
    processed_hash: str | None
    verdicts: tuple[tuple[str, str | None], ...]
    """``(gate role, verdict on processed_hash)`` for every configured gate."""
    delivery_issue: str | None = None
    """Why the discovered PR is not accepted as the delivery yet (see ``delivery``)."""

    def has_pr(self) -> bool:
        return self.pr_url is not None and not self.awaiting_pr and self.delivery_issue is None

    def is_approved(self) -> bool:
        return (
            self.processed_hash is not None
            and self.pending == 0
            and all(verdict == "pass" for _role, verdict in self.verdicts)
        )

    def is_capped(self) -> bool:
        return (
            self.round >= self.max_rounds and self.reviewed_round >= self.round and self.pending > 0
        )

    def reached(self, target: WaitTarget) -> bool:
        match target:
            case WaitTarget.PR:
                return self.has_pr()
            case WaitTarget.APPROVED:
                return self.is_approved()
            case WaitTarget.CAPPED:
                return self.is_capped()


def evaluate(snapshot: FlowSnapshot, target: WaitTarget) -> WaitState | None:
    """``REACHED``, ``CAPPED`` (terminal for any other target) or ``None`` to keep waiting."""
    if snapshot.reached(target):
        return WaitState.REACHED
    if target is not WaitTarget.CAPPED and snapshot.is_capped():
        return WaitState.CAPPED
    return None

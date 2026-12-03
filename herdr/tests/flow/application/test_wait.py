"""FlowWaiter: polls the state store on a fake clock (no real sleeps)."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from herdr_kit.flow.application.wait import FlowWaiter, WaitRequest
from herdr_kit.flow.domain.errors import FlowError
from herdr_kit.flow.domain.progress import WaitState, WaitTarget


@dataclass
class FakeClock:
    now: float = 100.0
    sleeps: list[float] = field(default_factory=list)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@dataclass
class ScriptedProgress:
    """FlowProgress whose values change after a given number of sleeps of ``clock``."""

    clock: FakeClock
    rounds: int = 0
    reviewed: int = -1
    pending: int = 0
    pr: str | None = None
    awaiting: bool = False
    issue: str | None = None
    processed: str | None = None
    verdicts: dict[tuple[str, str], str] = field(default_factory=dict)
    pr_after_sleeps: int | None = None

    def round(self) -> int:
        return self.rounds

    def reviewed_round(self) -> int:
        return self.reviewed

    def pending_count(self) -> int:
        return self.pending

    def pr_url(self) -> str | None:
        if self.pr_after_sleeps is not None and len(self.clock.sleeps) >= self.pr_after_sleeps:
            return "https://example.invalid/pr/7"
        return self.pr

    def awaiting_pr(self) -> bool:
        return self.awaiting

    def delivery_issue(self) -> str | None:
        return self.issue

    def processed_hash(self) -> str | None:
        return self.processed

    def verdict(self, role: str, diff_hash: str) -> str | None:
        return self.verdicts.get((role, diff_hash))


def request(target: WaitTarget, *, timeout_s: float | None = None) -> WaitRequest:
    return WaitRequest(
        key="demo@x",
        target=target,
        gates=("qa", "review"),
        max_rounds=2,
        timeout_s=timeout_s,
        poll_s=5,
    )


def test_an_already_reached_target_returns_without_sleeping() -> None:
    clock = FakeClock()
    progress = ScriptedProgress(clock, pr="https://example.invalid/pr/1", rounds=1)

    result = FlowWaiter(progress, clock).wait(request(WaitTarget.PR))

    assert result.state is WaitState.REACHED
    assert (result.key, result.target, result.round) == ("demo@x", WaitTarget.PR, 1)
    assert result.pr_url == "https://example.invalid/pr/1"
    assert result.elapsed_s == 0
    assert clock.sleeps == []


def test_polls_until_the_pr_appears() -> None:
    clock = FakeClock()
    progress = ScriptedProgress(clock, pr_after_sleeps=3)

    result = FlowWaiter(progress, clock).wait(request(WaitTarget.PR))

    assert result.state is WaitState.REACHED
    assert clock.sleeps == [5, 5, 5]
    assert result.elapsed_s == 15


def test_approved_needs_every_gate_to_pass_the_processed_diff() -> None:
    clock = FakeClock()
    verdicts = {("qa", "abc"): "pass", ("review", "abc"): "pass", ("qa", "old"): "fail"}
    progress = ScriptedProgress(clock, processed="abc", verdicts=verdicts)

    result = FlowWaiter(progress, clock).wait(request(WaitTarget.APPROVED))

    assert result.state is WaitState.REACHED


def test_hitting_the_cap_ends_a_wait_for_approval() -> None:
    clock = FakeClock()
    progress = ScriptedProgress(clock, rounds=2, reviewed=2, pending=3)

    result = FlowWaiter(progress, clock).wait(request(WaitTarget.APPROVED))

    assert result.state is WaitState.CAPPED
    assert result.round == 2


def test_capped_is_reached_when_it_is_the_target() -> None:
    clock = FakeClock()
    progress = ScriptedProgress(clock, rounds=2, reviewed=2, pending=1)

    assert FlowWaiter(progress, clock).wait(request(WaitTarget.CAPPED)).state is WaitState.REACHED


def test_a_drain_to_the_final_round_keeps_a_pr_wait_polling() -> None:
    """Round bumped to the cap but not reviewed yet: the PR can still come."""
    clock = FakeClock()
    progress = ScriptedProgress(clock, rounds=2, reviewed=1, pending=6, pr_after_sleeps=2)

    result = FlowWaiter(progress, clock).wait(request(WaitTarget.PR))

    assert result.state is WaitState.REACHED
    assert clock.sleeps == [5, 5]


def test_times_out_without_oversleeping_the_deadline() -> None:
    clock = FakeClock()
    progress = ScriptedProgress(clock)

    result = FlowWaiter(progress, clock).wait(request(WaitTarget.PR, timeout_s=12))

    assert result.state is WaitState.TIMEOUT
    assert clock.sleeps == [5, 5, 2]
    assert result.elapsed_s == 12
    assert result.pr_url is None


def test_a_zero_timeout_checks_once() -> None:
    clock = FakeClock()

    result = FlowWaiter(ScriptedProgress(clock), clock).wait(request(WaitTarget.PR, timeout_s=0))

    assert result.state is WaitState.TIMEOUT
    assert clock.sleeps == []


@pytest.mark.parametrize(
    ("timeout_s", "poll_s", "message"),
    [(-1, 5, "--timeout must be >= 0"), (None, 0, "--poll must be > 0")],
)
def test_request_validates_its_durations(
    timeout_s: float | None, poll_s: float, message: str
) -> None:
    with pytest.raises(FlowError, match=message):
        WaitRequest("k", WaitTarget.PR, (), 2, timeout_s=timeout_s, poll_s=poll_s)


def test_wait_until_pr_does_not_reach_while_the_pr_is_not_accepted_as_the_delivery() -> None:
    clock = FakeClock()
    progress = ScriptedProgress(clock, pr="https://example.invalid/pr/7", issue="sin key")

    result = FlowWaiter(progress, clock).wait(request(WaitTarget.PR, timeout_s=0))

    assert result.state is WaitState.TIMEOUT
    assert result.delivery_issue == "sin key"

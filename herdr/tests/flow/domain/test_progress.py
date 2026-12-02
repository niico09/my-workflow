"""When a flow has reached a wait target (pure domain, no mocks)."""

from __future__ import annotations

from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from herdr_kit.flow.domain.progress import FlowSnapshot, WaitState, WaitTarget, evaluate

BASE = FlowSnapshot(
    round=0,
    reviewed_round=-1,
    max_rounds=2,
    pending=0,
    pr_url=None,
    awaiting_pr=False,
    processed_hash=None,
    verdicts=(),
)
APPROVED = replace(BASE, processed_hash="abc", verdicts=(("qa", "pass"), ("review", "pass")))
CAPPED = replace(BASE, round=2, reviewed_round=2, pending=1)
WITH_PR = replace(BASE, pr_url="https://example.invalid/pr/1")


@pytest.mark.parametrize(
    ("snapshot", "target", "expected"),
    [
        (BASE, WaitTarget.PR, None),
        (WITH_PR, WaitTarget.PR, WaitState.REACHED),
        (replace(WITH_PR, awaiting_pr=True), WaitTarget.PR, None),
        (CAPPED, WaitTarget.PR, WaitState.CAPPED),
        (replace(CAPPED, pr_url="u"), WaitTarget.PR, WaitState.REACHED),
        (APPROVED, WaitTarget.APPROVED, WaitState.REACHED),
        (replace(APPROVED, verdicts=(("qa", "pass"), ("review", None))), WaitTarget.APPROVED, None),
        (
            replace(APPROVED, verdicts=(("qa", "pass"), ("review", "fail"))),
            WaitTarget.APPROVED,
            None,
        ),
        (replace(APPROVED, pending=1), WaitTarget.APPROVED, None),
        (replace(APPROVED, processed_hash=None), WaitTarget.APPROVED, None),
        (
            replace(APPROVED, processed_hash="abc", verdicts=()),
            WaitTarget.APPROVED,
            WaitState.REACHED,
        ),
        (CAPPED, WaitTarget.APPROVED, WaitState.CAPPED),
        (CAPPED, WaitTarget.CAPPED, WaitState.REACHED),
        (replace(CAPPED, pending=0), WaitTarget.CAPPED, None),
        (replace(CAPPED, round=1), WaitTarget.CAPPED, None),
        (replace(CAPPED, reviewed_round=1), WaitTarget.CAPPED, None),
        (BASE, WaitTarget.CAPPED, None),
    ],
)
def test_evaluate(snapshot: FlowSnapshot, target: WaitTarget, expected: WaitState | None) -> None:
    assert evaluate(snapshot, target) is expected


def test_targets_and_states_have_their_cli_spelling() -> None:
    assert [target.value for target in WaitTarget] == ["pr", "approved", "capped"]
    assert [state.value for state in WaitState] == ["reached", "capped", "timeout"]


# The real incident (acme-be@acme-01-admin-activity-metrics-callable, max_rounds=2): round 1
# was reviewed with 6 findings, the drain bumped ``round`` to 2 and was still prompting the
# developer. The final round had not been reviewed yet, so the relay had not stopped.
DRAIN_IN_FLIGHT = replace(BASE, round=2, reviewed_round=1, pending=6)


@pytest.mark.parametrize(
    ("snapshot", "capped"),
    [
        pytest.param(DRAIN_IN_FLIGHT, False, id="drain-to-final-round-in-flight"),
        pytest.param(replace(DRAIN_IN_FLIGHT, reviewed_round=-1), False, id="never-reviewed"),
        pytest.param(replace(DRAIN_IN_FLIGHT, reviewed_round=2), True, id="final-round-findings"),
        pytest.param(
            replace(DRAIN_IN_FLIGHT, reviewed_round=2, pending=0), False, id="final-round-passed"
        ),
        pytest.param(replace(DRAIN_IN_FLIGHT, round=1, reviewed_round=1), False, id="below-cap"),
        pytest.param(replace(DRAIN_IN_FLIGHT, pending=0), False, id="no-findings"),
        pytest.param(
            replace(DRAIN_IN_FLIGHT, round=3, reviewed_round=3), True, id="past-the-cap-reviewed"
        ),
    ],
)
def test_capped_only_once_the_final_round_was_reviewed_with_findings(
    snapshot: FlowSnapshot, capped: bool
) -> None:
    assert snapshot.is_capped() is capped


def test_a_drain_in_flight_does_not_end_a_wait_for_a_pr() -> None:
    assert evaluate(DRAIN_IN_FLIGHT, WaitTarget.PR) is None


@given(
    round_=st.integers(0, 5),
    reviewed=st.integers(-1, 5),
    max_rounds=st.integers(1, 4),
    pending=st.integers(0, 3),
)
def test_capped_matches_the_relay_refusing_to_drain(
    round_: int, reviewed: int, max_rounds: int, pending: int
) -> None:
    """Legacy ``drain`` refuses exactly when the reviewed round is at the cap with findings."""
    snapshot = replace(
        BASE, round=round_, reviewed_round=reviewed, max_rounds=max_rounds, pending=pending
    )
    relay_stopped = pending > 0 and reviewed >= round_ >= max_rounds
    assert snapshot.is_capped() is relay_stopped

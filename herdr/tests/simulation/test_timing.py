"""Each flow stage is timed in ``events.jsonl``: gates, the review cycle and the round."""

from __future__ import annotations

from typing import TYPE_CHECKING

from simulation.world import DIFF, URL, World

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli import _legacy_flow
from herdr_kit.flow.domain.events import summarize
from herdr_kit.shared.ports.herdr import CommandOutcome

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


class GateHerdr:
    """A herdr whose ``review`` gate fails to receive its prompt."""

    def prompt_agent(self, name: str, _text: str, _timeout_ms: int) -> CommandOutcome:
        return CommandOutcome(1, "agent_not_found") if name == "rev" else CommandOutcome(0, "")


def test_each_gate_prompt_is_a_timed_gate_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_legacy_flow, "HERDR", GateHerdr())
    state = FilesystemFlowState(tmp_path, "demo@feat")
    repo = {"gates": {"qa": "qa1", "review": "rev"}, "timeout_ms": 1000}

    errors = _legacy_flow.prompt_gates(
        repo, [("qa", "b"), ("review", "b")], parallel=False, state=state, round_number=1
    )

    assert errors == [("review", "agent_not_found")]
    gates = [(e.actor, e.result, e.round) for e in state.events() if e.action == "gate"]
    assert gates == [("qa", "ok", 1), ("review", "error", 1)]
    assert all(e.duration_ms is not None for e in state.events())


def test_without_a_state_no_gate_event_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_legacy_flow, "HERDR", GateHerdr())

    _legacy_flow.prompt_gates({"gates": {"qa": "qa1"}, "timeout_ms": 1}, [("qa", "b")], True)

    assert not any(tmp_path.iterdir())


def test_the_review_cycle_and_the_round_it_sends_carry_their_duration(world: World) -> None:
    world.verdict("qa", "pass")
    world.verdict("review", "fail")
    world.finding("review", diff=DIFF)

    world.cycle()

    timed = {(e.action, e.result): e.duration_ms for e in world.state.events()}
    assert timed[("review", "fail")] is not None
    assert timed[("round", "sent")] is not None


def test_a_simulated_cap_and_a_refused_pr_show_up_in_the_outcome_evals(world: World) -> None:
    world.at_round(2, reviewed=1)
    world.verdict("qa", "pass")
    world.verdict("review", "fail")
    world.finding("review", diff=DIFF)
    world.cycle()

    outcome = summarize({"flow": world.state.events()}).outcomes

    assert (outcome.flows_reviewed, outcome.flows_capped) == (1, 1)
    assert outcome.flows_first_review_passed == 0


def test_an_approved_diff_with_a_good_pr_counts_as_a_valid_delivery(world: World) -> None:
    world.approve()
    world.pr = {"url": URL, "state": "OPEN"}
    world.cycle()
    world.discover_pr()

    outcome = summarize({"flow": world.state.events()}).outcomes

    assert outcome.flows_first_review_passed == 1
    assert (outcome.flows_asked_delivery, outcome.flows_delivered) == (1, 1)

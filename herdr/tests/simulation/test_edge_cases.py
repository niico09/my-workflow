"""Edge cases of the review/drain/delivery loop, simulated (no agents, no herdr, no GitHub).

This is the pack to run before releasing a change to the flow:

    uv run pytest tests/simulation tests/characterization tests/flow

Each case is a short story over :class:`simulation.world.World` and asserts what
herdr-flow decided: who was prompted, who was notified, what counts as delivered.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from simulation.world import DIFF, KEY, OTHER_DIFF, URL, World
from support.sandbox import PACKAGE_COMMAND, Sandbox

from herdr_kit.cli import _legacy_flow
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE

if TYPE_CHECKING:
    from pathlib import Path

# -- the round cap ------------------------------------------------------------------- #


def test_cap_the_final_round_with_findings_stops_the_relay(world: World) -> None:
    world.at_round(2, reviewed=1)
    world.verdict("qa", "pass")
    world.verdict("review", "fail")
    world.finding("review", diff=DIFF)

    world.cycle()

    assert world.worker_prompts() == []
    assert [title for title, _ in world.herdr.notes] == [f"herdr-flow: {KEY} en el tope de rondas"]
    assert (world.state.root / "IMPOSSIBLE.md").exists()
    assert (world.state.round(), world.state.reviewed_round()) == (2, 2)


def test_cap_a_failing_round_below_the_cap_prompts_the_developer_once(world: World) -> None:
    world.verdict("qa", "fail")
    world.verdict("review", "pass")
    world.finding("qa", diff=DIFF)

    world.cycle()

    assert len(world.worker_prompts()) == 1
    assert world.state.round() == 1
    assert world.herdr.notes == []
    assert not (world.state.root / "IMPOSSIBLE.md").exists()


def test_cap_a_herdr_failure_in_the_drain_reverts_the_round_and_keeps_the_findings(
    world: World,
) -> None:
    world.herdr.prompt_ok = False
    world.verdict("qa", "fail")
    world.verdict("review", "pass")
    world.finding("qa", diff=DIFF)

    world.cycle()

    assert world.state.round() == 0
    assert world.state.pending_count() == 1


# -- gates --------------------------------------------------------------------------- #


def test_gates_a_silent_gate_is_a_finding_never_a_pass(world: World) -> None:
    world.verdict("qa", "pass")

    world.cycle()

    [prompt] = world.worker_prompts()
    assert "El gate review no publicó veredicto" in prompt
    assert world.sent == []
    assert not world.state.awaiting_pr()


def test_gates_a_blocked_gate_pauses_the_cycle_and_tells_the_owner(world: World) -> None:
    world.gate_status = "blocked"

    world.cycle()

    assert world.worker_prompts() == []
    assert world.sent == []
    assert [title for title, _ in world.herdr.notes] == [f"herdr-flow: {KEY} gate bloqueado"]
    assert world.state.processed_hash() == DIFF


def test_gates_a_diff_that_changes_during_the_review_is_dropped_and_reviewed_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    hashes = iter([OTHER_DIFF])
    monkeypatch.setattr(_legacy_flow, "candidate_hash", lambda *_a, **_k: next(hashes, OTHER_DIFF))
    world.approve()

    world.cycle()

    assert world.state.processed_hash() is None
    assert world.worker_prompts() == []
    assert world.sent == []
    assert any("el diff cambió durante la review" in line for line in world.logs)


# -- delivery ------------------------------------------------------------------------ #


def test_delivery_an_approved_diff_is_delivered_with_the_key_and_a_no_merge_order(
    world: World,
) -> None:
    world.approve()

    world.cycle()

    [text] = world.sent
    assert 'el mensaje empieza con "ACME-45: "' in text
    assert "NO mergees el PR" in text
    assert world.state.awaiting_pr()


def test_delivery_a_large_approved_diff_is_delivered_as_stacked_prs(world: World) -> None:
    world.diff_lines = 900
    world.approve()

    world.cycle()

    [text] = world.sent
    assert _legacy_flow.STACKED_MARKER in text
    assert "NO mergees ningún PR" in text
    assert "--force" in text  # the prompt forbids it, it never asks for it
    assert "400 líneas" in text or "umbral 400" in text


def test_delivery_minor_findings_ride_along_as_information_only(world: World) -> None:
    world.approve()
    world.finding("review", "minor: rename a variable", diff=DIFF)

    world.cycle()

    [text] = world.sent
    assert "Los gates APROBARON" in text
    assert "NO los apliques ahora" in text
    assert world.state.pending_count() == 0


def test_delivery_a_pr_without_the_key_in_its_title_is_not_a_delivery_until_fixed(
    world: World,
) -> None:
    world.approve()
    world.cycle()
    world.pr = {"url": URL, "state": "OPEN"}
    world.title = "login page"

    world.discover_pr()

    assert world.wait_until_pr() == "timeout"
    assert [title for title, _ in world.herdr.notes] == [f"herdr-flow: {KEY} entrega bloqueada"]

    world.title = "ACME-45: login page"
    world.discover_pr()

    assert world.wait_until_pr() == "reached"


def test_delivery_a_pr_merged_behind_the_flows_back_is_not_silently_a_delivery(
    world: World,
) -> None:
    world.approve()
    world.cycle()
    world.pr = {"url": URL, "state": "MERGED"}

    world.discover_pr()

    assert world.wait_until_pr() == "timeout"
    assert f"herdr-flow accept-delivery {KEY}" in (world.state.delivery_issue() or "")

    world.state.pr_file.write_text(f"{URL}\n", encoding="utf-8")
    world.state.accept_delivery(URL)

    assert world.wait_until_pr() == "reached"


def test_delivery_a_closed_pr_asks_for_a_reopen(world: World) -> None:
    world.approve()
    world.cycle()
    world.pr = {"url": URL, "state": "CLOSED"}

    world.discover_pr()

    assert f"gh pr reopen {URL}" in (world.state.delivery_issue() or "")
    assert world.wait_until_pr() == "timeout"


# -- late findings ------------------------------------------------------------------- #


def test_late_findings_wait_for_the_next_drain_while_the_pr_is_open(world: World) -> None:
    world.pr = {"url": URL, "state": "OPEN"}
    world.late_hash = OTHER_DIFF
    path = world.finding("review", diff=DIFF)

    lines = _legacy_flow.route_late(world.state, world.repo)

    assert path.exists()
    assert world.issues == []
    assert "entran en el próximo drain" in lines[0]


def test_late_findings_after_the_merge_become_an_issue_and_never_reach_the_developer(
    world: World,
) -> None:
    world.pr = {"url": URL, "state": "MERGED"}
    world.late_hash = OTHER_DIFF
    path = world.finding("review", diff=DIFF)

    lines = _legacy_flow.route_late(world.state, world.repo)

    assert world.issues == [path.name]
    assert lines[0].startswith("PR mergeado: issue ")
    assert world.worker_prompts() == []


# -- arming -------------------------------------------------------------------------- #


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path, PACKAGE_COMMAND)


def test_arm_a_branch_without_the_card_key_is_refused_before_anything_runs(
    sandbox: Sandbox,
) -> None:
    config = json.loads(sandbox.config_path.read_text(encoding="utf-8"))
    config["repos"]["demo"]["commit_key_prefix"] = "ACME"
    sandbox.write_config(config)

    refused = sandbox.run("arm", "demo@feat/login", "--dry-run")

    assert refused.returncode == EXIT_USAGE
    assert sandbox.calls() == []


def test_arm_a_repo_without_a_key_prefix_arms_any_branch(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "get"], rc=1, stderr="agent_not_found")
    sandbox.respond("herdr", ["worktree", "list"], stdout=json.dumps({"result": {"worktrees": []}}))

    armed = sandbox.run("arm", "demo@feat/login", "--dry-run")

    assert armed.returncode == EXIT_OK, armed.stderr

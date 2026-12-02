"""The watcher's review cycle records the reviewed round whatever the verdicts (package only).

``herdr-flow wait`` tells "the final round was reviewed with findings" (capped) from
"the drain to the final round is still prompting the developer" (not capped yet) by
``reviewed_round``, so the watcher must record it on failing reviews too, not only on
approvals. The frozen legacy script only recorded it on approval.
"""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, Any

import pytest

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli import _legacy_flow
from herdr_kit.cli._legacy_flow import EXIT_CAP, EXIT_OK

if TYPE_CHECKING:
    from pathlib import Path

DIFF = "ad82d5d8350d161e"
REPO: dict[str, Any] = {
    "name": "demo",
    "max_rounds": 2,
    "gates": {"qa": "demo-qa", "review": "demo-review"},
}


@pytest.fixture
def state(tmp_path: Path) -> FilesystemFlowState:
    flow = FilesystemFlowState(tmp_path, "demo")
    flow.ensure()
    return flow


@pytest.fixture
def gates_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gates answer at once and the diff does not move while they review."""
    monkeypatch.setattr(_legacy_flow, "build_brief", lambda *_a, **_k: "brief")
    monkeypatch.setattr(_legacy_flow, "prompt_gates", lambda *_a, **_k: [])
    monkeypatch.setattr(_legacy_flow, "_agent_status", lambda _name: "idle")
    monkeypatch.setattr(_legacy_flow, "candidate_hash", lambda *_a, **_k: DIFF)


def cycle(state: FilesystemFlowState, monkeypatch: pytest.MonkeyPatch, drain_rc: int) -> None:
    monkeypatch.setattr(_legacy_flow, "cmd_drain", lambda _args: drain_rc)
    args = argparse.Namespace(config=None, state_dir=None, repo="demo")
    _legacy_flow.run_cycle(
        args,
        REPO,
        state,
        list(REPO["gates"]),
        {},
        "/nowhere",
        DIFF,
        lambda _msg: None,
        lambda _text: None,
    )


def fail(state: FilesystemFlowState, role: str) -> None:
    state.verdict_dir.mkdir(parents=True, exist_ok=True)
    (state.verdict_dir / f"{role}.{DIFF}").write_text("fail\n", encoding="utf-8")
    (state.inbox / f"{role}-finding.md").write_text("finding\n", encoding="utf-8")


@pytest.mark.usefixtures("gates_answer")
def test_a_failing_review_records_the_round_it_reviewed(
    state: FilesystemFlowState, monkeypatch: pytest.MonkeyPatch
) -> None:
    state.set_round(1)
    fail(state, "qa")
    fail(state, "review")

    cycle(state, monkeypatch, EXIT_OK)

    assert state.reviewed_round() == 1


@pytest.mark.usefixtures("gates_answer")
def test_a_failing_final_round_leaves_the_flow_capped_for_waiters(
    state: FilesystemFlowState, monkeypatch: pytest.MonkeyPatch
) -> None:
    state.set_round(2)
    state.set_reviewed_round(1)
    fail(state, "review")
    (state.verdict_dir / f"qa.{DIFF}").write_text("pass\n", encoding="utf-8")

    cycle(state, monkeypatch, EXIT_CAP)

    assert (state.round(), state.reviewed_round(), state.pending_count()) == (2, 2, 1)

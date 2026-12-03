"""At the round cap the flow leaves a local IMPOSSIBLE.md (packaged CLI only).

The cap itself is unchanged (exit 3, a notification, never another prompt); the file adds
what a person needs to retry the task later, without the findings' bodies.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from support.sandbox import PACKAGE_COMMAND, Sandbox

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli import _legacy_flow
from herdr_kit.cli.exit_codes import EXIT_CAP

if TYPE_CHECKING:
    from pathlib import Path

DIFF = "ad82d5d8350d161e"
BODY = "rotate the key: API_TOKEN=abc123def456 in config.ts"


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path, PACKAGE_COMMAND)


def capped_flow(sandbox: Sandbox) -> Path:
    flow = sandbox.flow_dir("demo")
    (flow / "inbox").mkdir(parents=True)
    (flow / "inbox" / "review-20261203T013000-0001.md").write_text(BODY + "\n", encoding="utf-8")
    (flow / "verdicts").mkdir()
    (flow / "verdicts" / f"qa.{DIFF}").write_text("pass\n", encoding="utf-8")
    (flow / "verdicts" / f"review.{DIFF}").write_text("fail\n", encoding="utf-8")
    (flow / "processed_hash").write_text(f"{DIFF}\n", encoding="utf-8")
    (flow / "task.md").write_text("task\n", encoding="utf-8")
    (flow / "round").write_text("2\n", encoding="utf-8")
    return flow


def test_the_cap_leaves_an_impossible_file_next_to_the_flow_state(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["notification"], rc=0)
    flow = capped_flow(sandbox)

    proc = sandbox.run("drain", "demo")

    assert proc.returncode == EXIT_CAP
    text = (flow / "IMPOSSIBLE.md").read_text(encoding="utf-8")
    assert text.startswith("# IMPOSSIBLE: demo no cerró en 2/2 rondas")
    assert DIFF in text
    assert "  - qa: pass" in text
    assert "  - review: fail" in text
    assert "review-20261203T013000-0001.md" in text
    assert str(flow / "task.md") in text


def test_the_file_holds_names_not_finding_bodies_or_secrets(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["notification"], rc=0)
    flow = capped_flow(sandbox)

    sandbox.run("drain", "demo")

    text = (flow / "IMPOSSIBLE.md").read_text(encoding="utf-8")
    assert "abc123def456" not in text
    assert "API_TOKEN" not in text
    assert "rotate the key" not in text


def test_the_notification_points_at_the_file_and_no_prompt_is_ever_sent(
    sandbox: Sandbox,
) -> None:
    sandbox.respond("herdr", ["notification"], rc=0)
    flow = capped_flow(sandbox)

    sandbox.run("drain", "demo")
    sandbox.run("drain", "demo")

    calls = sandbox.calls("herdr")
    assert all(call[0] == "notification" for call in calls)
    assert len(calls) == 2
    assert f"Detalle en {flow / 'IMPOSSIBLE.md'}" in json.dumps(calls[0])


def test_a_flow_below_the_cap_leaves_no_file(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "prompt"], rc=0)
    flow = capped_flow(sandbox)
    (flow / "round").write_text("0\n", encoding="utf-8")

    proc = sandbox.run("drain", "demo")

    assert proc.returncode == 0, proc.stderr
    assert not (flow / "IMPOSSIBLE.md").exists()


def test_the_cap_notification_goes_out_even_when_the_state_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(_legacy_flow.HERDR, "notify", lambda t, b: sent.append((t, b)))
    state = FilesystemFlowState(tmp_path, "demo")
    state.ensure()

    def unreadable() -> list[Path]:
        raise OSError("inbox unreadable")

    monkeypatch.setattr(state, "pending", unreadable)
    repo = {"name": "demo", "max_rounds": 2, "gates": {"qa": "qa-agent"}}

    _legacy_flow.notify_cap(state, repo, 2)

    assert len(sent) == 1
    assert "Detalle en" not in sent[0][1]
    assert not (tmp_path / "demo" / "IMPOSSIBLE.md").exists()

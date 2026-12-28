"""Implementation notes: the developer is told where to log departures, and gates read
them first when the log exists and is not empty. Without notes, gate briefs are unchanged."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from support.prompt_golden import assert_prompt_golden
from support.sandbox import PACKAGE_COMMAND, Sandbox, default_config

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli import _legacy_flow as flow
from herdr_kit.cli.exit_codes import EXIT_OK

if TYPE_CHECKING:
    from pathlib import Path

NOTES = "- Used a soft delete instead of DELETE: the task said remove, but rows are audited.\n"


def setup(tmp_path: Path) -> tuple[Sandbox, Path, Path]:
    box = Sandbox(tmp_path, PACKAGE_COMMAND)
    box.write_config(default_config(box.checkout))
    box.respond("herdr", ["agent", "prompt"])
    repo = box.git_repo()
    flow_dir = box.flow_dir("demo")
    flow_dir.mkdir(parents=True)
    (flow_dir / "cwd").write_text(f"{repo}\n", encoding="utf-8")
    return box, repo, flow_dir


def prompted_briefs(box: Sandbox) -> list[str]:
    return [
        arg
        for call in box.calls("herdr")
        if call[:2] == ["agent", "prompt"]
        for arg in call[2:]
        if "[Herdr flow]" in arg
    ]


def test_the_notes_path_lives_in_the_flow_state(tmp_path: Path) -> None:
    state = FilesystemFlowState(tmp_path, "demo@feat/x")
    assert state.implementation_notes_file == tmp_path / "demo@feat/x" / "implementation-notes.md"


def test_gates_read_the_notes_when_present(tmp_path: Path) -> None:
    box, _repo, flow_dir = setup(tmp_path)
    (flow_dir / "implementation-notes.md").write_text(NOTES, encoding="utf-8")

    proc = box.run("review", "demo")

    assert proc.returncode == EXIT_OK, proc.stderr
    briefs = prompted_briefs(box)
    assert len(briefs) == 2
    for brief in briefs:
        assert "## Implementation notes (read first)" in brief
        assert str(flow_dir / "implementation-notes.md") in brief
        assert "Used a soft delete instead of DELETE" in brief


@pytest.mark.parametrize("content", [None, "", "  \n"])
def test_without_notes_the_gate_briefs_are_unchanged(tmp_path: Path, content: str | None) -> None:
    box, _repo, flow_dir = setup(tmp_path)
    if content is not None:
        (flow_dir / "implementation-notes.md").write_text(content, encoding="utf-8")

    proc = box.run("review", "demo", "--dry-run")

    assert proc.returncode == EXIT_OK, proc.stderr
    assert "Implementation notes" not in proc.stdout


def test_secrets_in_the_notes_are_masked_in_the_brief(tmp_path: Path) -> None:
    state = FilesystemFlowState(tmp_path, "demo@feat/x")
    state.ensure()
    token = "ghp_" + "c" * 36
    state.implementation_notes_file.write_text(f"- kept token {token} in env\n", encoding="utf-8")
    repo = {"name": "demo@feat/x", "max_rounds": 2, "path": "/work/demo"}

    brief = flow.build_brief(repo, "qa", 0, None, None, "0123456789abcdef", state=state)

    assert token not in brief
    assert "***" in brief


def test_the_notes_section_is_pinned_byte_for_byte(tmp_path: Path) -> None:
    state = FilesystemFlowState(tmp_path, "demo@feat/x")
    state.ensure()
    state.implementation_notes_file.write_text(NOTES, encoding="utf-8")
    repo = {"name": "demo@feat/x", "max_rounds": 2, "path": "/work/demo"}

    brief = flow.build_brief(
        repo, "review", 1, {"focus": "design"}, "/work/wt", "0123456789abcdef", state=state
    )

    assert_prompt_golden(
        "flow_gate_brief_implementation_notes.txt", brief.replace(str(tmp_path), "<state>")
    )


def test_the_developer_notes_instruction_is_pinned_byte_for_byte(tmp_path: Path) -> None:
    state = FilesystemFlowState(tmp_path, "demo@feat/x")
    contract = flow.developer_contract("demo@feat/x")

    message = flow._with_notes_instruction(contract, state)

    assert_prompt_golden(
        "flow_developer_notes_instruction.txt", message.replace(str(tmp_path), "<state>")
    )


def test_reset_and_rearm_forget_the_previous_tasks_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box, repo, flow_dir = setup(tmp_path)
    notes = flow_dir / "implementation-notes.md"
    notes.write_text(NOTES, encoding="utf-8")

    proc = box.run("reset", "demo")

    assert proc.returncode == EXIT_OK, proc.stderr
    assert not notes.exists()

    notes.write_text(NOTES, encoding="utf-8")
    monkeypatch.setattr(flow, "start_watcher", lambda _state_dir, _key: "watcher: fake")
    flow.record_flow(box.state_dir, "demo", str(repo))
    assert not notes.exists()

"""The PR delivery prompt asks for a human-review block ("Before you read the diff") in
the PR body, and folds the implementation notes into it when they exist."""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

from support.prompt_golden import assert_prompt_golden

from herdr_kit.cli import _legacy_flow as flow

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

NOTES = "- Used a soft delete instead of DELETE: rows are audited.\n"


def delivery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Path]:
    monkeypatch.setattr(flow, "flow_pr", lambda _state, _repo: None)
    config = {
        "repos": {
            "demo": {
                "worker": "demo-dev",
                "path": str(tmp_path),
                "commit_key_prefix": "acme",
                "stack_threshold_lines": 0,
            }
        }
    }
    repo = flow.resolve_flow(config, "demo@acme-45-login")
    state = flow.RepoState(tmp_path / "state", "demo@acme-45-login")
    state.ensure()
    state.branch_file.write_text("acme-45-login\n")
    state.base_file.write_text("develop\n")
    return flow.delivery_prompt(config, repo, state, "0123456789abcdef"), state.root


def test_delivery_prompt_asks_for_the_review_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt, _root = delivery(tmp_path, monkeypatch)

    assert "## Before you read the diff" in prompt
    for label in (
        "**Hardest to undo if wrong:**",
        "**What was checked:**",
        "**Not checked:**",
        "**Decisions & departures:**",
    ):
        assert label in prompt
    assert "implementation-notes.md" not in prompt


def git(repo: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    subprocess.run(["git", "-C", str(repo), *args], check=True, env=env, capture_output=True)


def test_stacked_delivery_also_asks_for_the_review_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flow, "flow_pr", lambda _state, _repo: None)
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
    (repo_dir / "app.txt").write_text("one\n")
    git(repo_dir, "add", "-A")
    git(repo_dir, "commit", "-q", "-m", "init")
    (repo_dir / "app.txt").write_text("one\ntwo\nthree\n")
    config = {
        "repos": {
            "demo": {
                "worker": "demo-dev",
                "path": str(repo_dir),
                "commit_key_prefix": "acme",
                "stack_threshold_lines": 1,
            }
        }
    }
    repo = flow.resolve_flow(config, "demo@acme-45-login")
    state = flow.RepoState(tmp_path / "state", "demo@acme-45-login")
    state.ensure()
    state.branch_file.write_text("acme-45-login\n")
    state.base_file.write_text("develop\n")
    state.cwd_file.write_text(f"{repo_dir}\n")

    prompt = flow.delivery_prompt(config, repo, state, "0123456789abcdef")

    assert flow.STACKED_MARKER in prompt
    assert prompt.count("## Before you read the diff") == 1


def test_recorded_notes_are_included_for_decisions_and_departures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "state" / "demo@acme-45-login"
    root.mkdir(parents=True)
    (root / "implementation-notes.md").write_text(NOTES, encoding="utf-8")

    prompt, _root = delivery(tmp_path, monkeypatch)

    assert str(root / "implementation-notes.md") in prompt
    assert "Used a soft delete instead of DELETE" in prompt
    assert prompt.index("## Before you read the diff") < prompt.index("Used a soft delete")


def test_blank_notes_are_not_included(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "state" / "demo@acme-45-login"
    root.mkdir(parents=True)
    (root / "implementation-notes.md").write_text("\n \n", encoding="utf-8")

    prompt, _root = delivery(tmp_path, monkeypatch)

    assert "implementation-notes.md" not in prompt


def test_the_review_block_with_notes_is_pinned_byte_for_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "state" / "demo@acme-45-login"
    root.mkdir(parents=True)
    (root / "implementation-notes.md").write_text(NOTES, encoding="utf-8")

    prompt, _root = delivery(tmp_path, monkeypatch)

    assert_prompt_golden(
        "flow_delivery_review_guide_with_notes.txt", prompt.replace(str(tmp_path), "<tmp>")
    )

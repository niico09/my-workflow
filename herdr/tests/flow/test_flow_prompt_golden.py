"""Byte-for-byte goldens of herdr-flow prompts not already pinned by tests/characterization."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from support.harness import builtin_harness
from support.prompt_golden import assert_prompt_golden

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli import _legacy_flow as flow
from herdr_kit.flow.application.onboarding import DeveloperOnboarding

if TYPE_CHECKING:
    from pathlib import Path

REPO = {"name": "demo@feat/x", "max_rounds": 2, "path": "/work/demo"}


def _findings(tmp_path: Path) -> list[Path]:
    qa = tmp_path / "qa-20260102T030405-0001.md"
    review = tmp_path / "review-20260102T030406-0001.md"
    qa.write_text("<!-- herdr-flow role=qa diff=- -->\nN+1 in list()\n")
    review.write_text("  minor: a.py:3 naming  \n")
    return [qa, review]


def test_approved_findings_prompt(tmp_path: Path) -> None:
    text = flow.approved_findings_prompt(REPO, 1, _findings(tmp_path))

    assert_prompt_golden("flow_findings_approved.txt", text)


@pytest.mark.parametrize("task", [None, "# Login\n\nAdd the login form."])
def test_first_developer_message(tmp_path: Path, task: str | None) -> None:
    state = FilesystemFlowState(tmp_path, "demo@feat/x")
    state.save_task(task)
    contract = flow.DEVELOPER_CONTRACT.format(key="demo@feat/x")

    message = DeveloperOnboarding(state, builtin_harness()).claim_first_message(contract)

    assert message is not None
    name = "flow_first_message_task.txt" if task else "flow_first_message_ack.txt"
    assert_prompt_golden(name, message)


@pytest.mark.parametrize(
    ("prefix", "pr", "golden"),
    [
        ("", None, "flow_delivery_new_pr_infer.txt"),
        (
            "acme",
            {"url": "https://example.invalid/pr/45", "state": "OPEN"},
            "flow_delivery_open_pr_key.txt",
        ),
    ],
)
def test_delivery_prompt_alternatives(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prefix: str,
    pr: dict[str, str] | None,
    golden: str,
) -> None:
    monkeypatch.setattr(flow, "flow_pr", lambda _state, _repo: pr)
    config = {
        "repos": {
            "demo": {
                "worker": "demo-dev",
                "path": str(tmp_path),
                "commit_key_prefix": prefix,
                "stack_threshold_lines": 0,
            }
        }
    }
    repo = flow.resolve_flow(config, "demo@acme-45-login")
    state = flow.RepoState(tmp_path / "state", "demo@acme-45-login")
    state.ensure()
    state.branch_file.write_text("acme-45-login\n")
    state.base_file.write_text("develop\n")

    assert_prompt_golden(golden, flow.delivery_prompt(config, repo, state, "0123456789abcdef"))

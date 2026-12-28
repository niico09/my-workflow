"""Prompt texts sent to agents. Golden files freeze them byte for byte."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Protocol

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from types import ModuleType

    from conftest import Sandbox

Golden = "Callable[[str, str], None]"

REPO = {"name": "demo@feat/x", "max_rounds": 2, "path": "/work/demo"}


def test_developer_contract(legacy: ModuleType, golden: Callable[[str, str], None]) -> None:
    golden("developer_contract.txt", legacy.DEVELOPER_CONTRACT.format(key="demo@feat/x") + "\n")


def test_build_prompt_concatenates_findings_by_role(
    legacy: ModuleType, tmp_path: Path, golden: Callable[[str, str], None]
) -> None:
    qa = tmp_path / "qa-20260102T030405-0001.md"
    review = tmp_path / "review-20260102T030406-0001.md"
    qa.write_text("<!-- herdr-flow role=qa diff=- -->\nN+1 in list()\n")
    review.write_text("  blocker: a.py:3 leaks a handle  \n")

    golden("build_prompt.txt", legacy.build_prompt(REPO, 2, [qa, review]))


def test_build_brief_minimal(legacy: ModuleType, golden: Callable[[str, str], None]) -> None:
    golden("build_brief_minimal.txt", legacy.build_brief(REPO, "qa", 0))


def test_build_brief_with_profile_cwd_and_hash(
    legacy: ModuleType, golden: Callable[[str, str], None]
) -> None:
    profile = {"focus": "security and data exposure", "skills": ["/s/a/SKILL.md", "/s/b/SKILL.md"]}

    golden(
        "build_brief_full.txt",
        legacy.build_brief(REPO, "review", 1, profile, "/work/wt", "0123456789abcdef"),
    )


def test_stacked_delivery_steps_new_stack(
    legacy: ModuleType, golden: Callable[[str, str], None]
) -> None:
    steps = legacy.stacked_delivery_steps(
        "feat/x", "main", None, "MSG", "0123456789abcdef", 950, 400
    )
    golden("stacked_delivery_new.txt", "\n".join(steps))


def test_stacked_delivery_steps_continues_an_open_part(
    legacy: ModuleType, golden: Callable[[str, str], None]
) -> None:
    pr = {"url": "https://example.invalid/pr/7", "state": "OPEN"}
    steps = legacy.stacked_delivery_steps(
        "feat/x-part2", "main", pr, "MSG", "0123456789abcdef", 401, 400
    )
    golden("stacked_delivery_open_part.txt", "\n".join(steps))


def test_orchestrator_brief(
    legacy: ModuleType, sandbox: Sandbox, golden: Callable[[str, str], None]
) -> None:
    proc = sandbox.run("brief", "acme")

    assert proc.returncode == 0
    assert (
        proc.stdout
        == legacy.build_orchestrator_brief(json.loads(sandbox.config_path.read_text()), "acme")
        + "\n"
    )
    golden("orchestrator_brief.txt", proc.stdout)


def test_brief_unknown_parent(sandbox: Sandbox) -> None:
    proc = sandbox.run("brief", "nope")

    assert proc.returncode == 1
    assert "no parent 'nope' (have: acme)" in proc.stderr


class Implementation(Protocol):
    """The implementation under test, as tests/characterization/conftest.py describes it."""

    name: str


REVIEW_GUIDE_START = "\n\nBloque para la review humana:"


def without_package_review_guide(text: str, implementation: Implementation) -> str:
    """Drop the package-only human-review block appended to the delivery prompt.

    Deliberate divergence: the package asks the developer to add a "Before you read the
    diff" section to the PR body (pinned by tests/golden/prompts/flow_delivery_*.txt).
    The frozen legacy script does not, so the shared golden keeps the legacy text.
    """
    if implementation.name != "package":
        return text
    head, marker, _rest = text.partition(REVIEW_GUIDE_START)
    assert marker, "package delivery prompt lacks the human-review block"
    return head


# --------------------------------------------------------------------------- delivery_prompt


def delivery_setup(
    inprocess: Sandbox, legacy: ModuleType, *, prefix: str, threshold: int, cwd: Path | None
) -> tuple[dict[str, Any], dict[str, Any], Any]:
    config = {
        "repos": {
            "demo": {
                "worker": "demo-dev",
                "gates": {"qa": "demo-qa", "review": "demo-rev"},
                "path": str(inprocess.checkout),
                "commit_key_prefix": prefix,
                "stack_threshold_lines": threshold,
            },
        },
    }
    repo = legacy.resolve_flow(config, "demo@acme-45-login")
    state = legacy.RepoState(inprocess.state_dir, "demo@acme-45-login")
    state.ensure()
    state.branch_file.write_text("acme-45-login\n")
    state.base_file.write_text("develop\n")
    if cwd is not None:
        state.cwd_file.write_text(f"{cwd}\n")
    return config, repo, state


def test_delivery_prompt_opens_a_pr_with_commit_key(
    inprocess: Sandbox,
    legacy: ModuleType,
    golden: Callable[[str, str], None],
    implementation: Implementation,
) -> None:
    inprocess.respond("gh", ["pr", "view"], rc=1, stderr="no pull requests found")
    config, repo, state = delivery_setup(inprocess, legacy, prefix="acme", threshold=0, cwd=None)

    text = legacy.delivery_prompt(config, repo, state, "0123456789abcdef")

    golden("delivery_new_pr.txt", without_package_review_guide(text, implementation))
    assert inprocess.calls("gh") == [["pr", "view", "acme-45-login", "--json", "url,state"]]


def test_delivery_prompt_reuses_an_open_pr_and_infers_message_format(
    inprocess: Sandbox,
    legacy: ModuleType,
    golden: Callable[[str, str], None],
    implementation: Implementation,
) -> None:
    pr = {"url": "https://example.invalid/pr/45", "state": "OPEN"}
    inprocess.respond("gh", ["pr", "view"], stdout=json.dumps(pr))
    config, repo, state = delivery_setup(inprocess, legacy, prefix="", threshold=0, cwd=None)

    text = legacy.delivery_prompt(config, repo, state, "0123456789abcdef")

    golden("delivery_open_pr.txt", without_package_review_guide(text, implementation))
    assert state.pr_file.read_text() == "https://example.invalid/pr/45\n"


@pytest.mark.parametrize(("threshold", "stacked"), [(1, True), (2, False)])
def test_delivery_prompt_switches_to_stacked_prs_above_threshold(
    inprocess: Sandbox, legacy: ModuleType, threshold: int, stacked: bool
) -> None:
    inprocess.respond("gh", ["pr", "view"], rc=1)
    repo_dir = inprocess.git_repo()
    (repo_dir / "app.txt").write_text("one\ntwo\nthree\n")  # two added lines vs HEAD
    (repo_dir / "uv.lock").write_text("lockfiles\ndo not\ncount\n")
    config, repo, state = delivery_setup(
        inprocess, legacy, prefix="acme", threshold=threshold, cwd=repo_dir
    )

    assert legacy.diff_lines(str(repo_dir)) == 2
    text = legacy.delivery_prompt(config, repo, state, "0123456789abcdef")

    assert (legacy.STACKED_MARKER in text) is stacked

"""A new flow worktree starts from the latest base branch (packaged CLI only).

`arm` fetches the repo's base branch from origin before it asks herdr to create a
worktree, and creates it from `origin/<base>`, so every new task starts from what is
upstream now, not from whatever the main checkout last pulled. Reopening a worktree
that already exists touches nothing.
"""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest
from support.sandbox import PACKAGE_COMMAND, Sandbox

if TYPE_CHECKING:
    from pathlib import Path

NO_WORKTREES = json.dumps({"result": {"worktrees": []}})


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    box = Sandbox(tmp_path, PACKAGE_COMMAND)
    box.respond("herdr", ["agent", "get"], rc=1, stderr="agent_not_found")
    # Stop right after the create call: what comes later (tabs, panes) is not under test.
    box.respond("herdr", ["worktree", "create"], rc=1, stderr="stop here")
    box.respond("herdr", ["worktree", "open"], rc=1, stderr="stop here")
    return box


def git(sandbox: Sandbox, cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        env=sandbox.env,
        check=True,
    )
    return proc.stdout.strip()


def with_base_branch(sandbox: Sandbox, base: str = "development") -> None:
    config = json.loads(sandbox.config_path.read_text(encoding="utf-8"))
    config["repos"]["demo"]["base_branch"] = base
    sandbox.write_config(config)


def stale_checkout(sandbox: Sandbox, tmp_path: Path) -> str:
    """origin/development is one commit ahead of what the checkout has fetched.

    Returns the commit upstream has now.
    """
    origin = tmp_path / "origin.git"
    git(sandbox, tmp_path, "init", "--quiet", "--bare", str(origin))
    checkout = sandbox.checkout
    git(sandbox, checkout, "init", "--quiet", "-b", "development")
    git(sandbox, checkout, "commit", "--quiet", "--allow-empty", "-m", "first")
    git(sandbox, checkout, "remote", "add", "origin", str(origin))
    git(sandbox, checkout, "push", "--quiet", "origin", "development")
    other = tmp_path / "other"
    git(sandbox, tmp_path, "clone", "--quiet", "-b", "development", str(origin), str(other))
    git(sandbox, other, "commit", "--quiet", "--allow-empty", "-m", "second")
    git(sandbox, other, "push", "--quiet", "origin", "development")
    return git(sandbox, other, "rev-parse", "HEAD")


def herdr_calls(sandbox: Sandbox, command: str) -> list[list[str]]:
    return [argv for argv in sandbox.calls("herdr") if argv[:2] == ["worktree", command]]


def test_a_new_worktree_starts_from_the_freshly_fetched_base(
    sandbox: Sandbox, tmp_path: Path
) -> None:
    with_base_branch(sandbox)
    upstream = stale_checkout(sandbox, tmp_path)
    sandbox.respond("herdr", ["worktree", "list"], stdout=NO_WORKTREES)

    sandbox.run("arm", "demo@feat/login")

    assert git(sandbox, sandbox.checkout, "rev-parse", "origin/development") == upstream
    [create] = herdr_calls(sandbox, "create")
    assert create[create.index("--base") + 1] == "origin/development"


def test_the_pr_base_option_also_names_the_start_point(sandbox: Sandbox, tmp_path: Path) -> None:
    with_base_branch(sandbox, "main")
    stale_checkout(sandbox, tmp_path)
    sandbox.respond("herdr", ["worktree", "list"], stdout=NO_WORKTREES)

    sandbox.run("arm", "demo@feat/login", "--base", "development")

    [create] = herdr_calls(sandbox, "create")
    assert create[create.index("--base") + 1] == "origin/development"


def test_a_failed_fetch_stops_arm_before_any_worktree_is_created(
    sandbox: Sandbox, tmp_path: Path
) -> None:
    with_base_branch(sandbox)
    stale_checkout(sandbox, tmp_path)
    git(sandbox, sandbox.checkout, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    sandbox.respond("herdr", ["worktree", "list"], stdout=NO_WORKTREES)

    proc = sandbox.run("arm", "demo@feat/login")

    assert proc.returncode != 0
    assert "git fetch origin development" in proc.stderr
    assert herdr_calls(sandbox, "create") == []


def test_a_repo_without_origin_starts_from_its_local_base(sandbox: Sandbox) -> None:
    with_base_branch(sandbox)
    git(sandbox, sandbox.checkout, "init", "--quiet", "-b", "development")
    git(sandbox, sandbox.checkout, "commit", "--quiet", "--allow-empty", "-m", "first")
    sandbox.respond("herdr", ["worktree", "list"], stdout=NO_WORKTREES)

    sandbox.run("arm", "demo@feat/login")

    [create] = herdr_calls(sandbox, "create")
    assert create[create.index("--base") + 1] == "development"


def test_reopening_an_existing_worktree_fetches_nothing_and_keeps_its_branch(
    sandbox: Sandbox, tmp_path: Path
) -> None:
    with_base_branch(sandbox)
    stale_checkout(sandbox, tmp_path)
    before = git(sandbox, sandbox.checkout, "rev-parse", "origin/development")
    sandbox.respond(
        "herdr",
        ["worktree", "list"],
        stdout=json.dumps(
            {
                "result": {
                    "worktrees": [
                        {"branch": "feat/login", "path": "/wt/login", "is_linked_worktree": True}
                    ]
                }
            }
        ),
    )

    sandbox.run("arm", "demo@feat/login")

    assert git(sandbox, sandbox.checkout, "rev-parse", "origin/development") == before
    [opened] = herdr_calls(sandbox, "open")
    assert "--base" not in opened

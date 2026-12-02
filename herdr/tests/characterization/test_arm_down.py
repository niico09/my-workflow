"""arm --dry-run and down --dry-run: the exact herdr argv they issue and the plan they print.

Only read-only herdr calls happen in these paths (``agent get``, ``workspace list``,
``worktree list``, ``agent list``), and they are answered by the recording fake.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from herdr_kit.cli.exit_codes import EXIT_ALREADY_ARMED

if TYPE_CHECKING:
    from conftest import Implementation, Sandbox

AGENT_GET_MISSING = {"rc": 1, "stderr": "agent_not_found"}


def agent_gets(*names: str) -> list[list[str]]:
    return [["agent", "get", name] for name in names]


def test_arm_dry_run_repo_key_resolves_workspace_and_prints_layout_plan(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "get"], **AGENT_GET_MISSING)
    sandbox.respond(
        "herdr",
        ["workspace", "list"],
        stdout=json.dumps(
            {
                "result": {
                    "workspaces": [
                        {"workspace_id": "w-other", "label": "Other"},
                        {"workspace_id": "w-demo", "label": "Demo"},
                    ]
                }
            }
        ),
    )

    proc = sandbox.run("arm", "demo", "--dry-run")

    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {
        "would_apply": "demo-layout",
        "workspace": "w-demo",
        "agents": {"developer": "demo-dev", "qa": "demo-qa", "review": "demo-rev"},
        "kind": "pi",
        "existing_agents": [],
    }
    assert sandbox.calls() == [
        *agent_gets("demo-dev", "demo-qa", "demo-rev"),
        ["workspace", "list"],
    ]


def test_arm_dry_run_branch_key_plans_a_new_worktree(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "get", "demo-qa-feat-login"], rc=0, stdout="{}")
    sandbox.respond("herdr", ["agent", "get"], **AGENT_GET_MISSING)
    sandbox.respond(
        "herdr",
        ["worktree", "list"],
        stdout=json.dumps(
            {
                "result": {
                    "worktrees": [
                        {
                            "branch": "main",
                            "path": str(sandbox.checkout),
                            "is_linked_worktree": False,
                        },
                    ]
                }
            }
        ),
    )

    proc = sandbox.run("arm", "demo@feat/Login", "--dry-run")

    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {
        "would_create_worktree": "feat/Login",
        "cwd": str(sandbox.checkout),
        "worktree_path": None,
        "tab": {"workspace": "Demo", "label": "demo@feat/Login"},
        "agents": {
            "developer": "demo-dev-feat-login",
            "qa": "demo-qa-feat-login",
            "review": "demo-rev-feat-login",
        },
        "kind": "pi",
        "existing_agents": ["demo-qa-feat-login"],
    }
    assert sandbox.calls() == [
        *agent_gets("demo-dev-feat-login", "demo-qa-feat-login", "demo-rev-feat-login"),
        ["worktree", "list", "--cwd", str(sandbox.checkout)],
    ]


def test_arm_dry_run_branch_key_reopens_worktree_by_slug(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "get"], **AGENT_GET_MISSING)
    sandbox.respond(
        "herdr",
        ["worktree", "list"],
        stdout=json.dumps(
            {
                "result": {
                    "worktrees": [
                        {"branch": "feat/login", "path": "/wt/login", "is_linked_worktree": True},
                    ]
                }
            }
        ),
    )

    proc = sandbox.run("arm", "demo@feat-login", "--dry-run")

    plan = json.loads(proc.stdout)
    assert plan["would_open_worktree"] == "feat/login"
    assert plan["worktree_path"] == "/wt/login"


def test_arm_refuses_slug_matching_two_worktrees(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "get"], **AGENT_GET_MISSING)
    sandbox.respond(
        "herdr",
        ["worktree", "list"],
        stdout=json.dumps(
            {
                "result": {
                    "worktrees": [
                        {"branch": "feat/login", "path": "/a", "is_linked_worktree": True},
                        {"branch": "feat-login", "path": "/b", "is_linked_worktree": True},
                    ]
                }
            }
        ),
    )

    proc = sandbox.run("arm", "demo@Feat_Login", "--dry-run")

    assert proc.returncode == 1
    assert "matches more than one worktree (feat-login, feat/login)" in proc.stderr


def test_arm_refuses_before_any_mutation_when_agents_are_alive(
    sandbox: Sandbox, implementation: Implementation
) -> None:
    sandbox.respond("herdr", ["agent", "get"], rc=0, stdout="{}")

    proc = sandbox.run("arm", "demo@feat/x")

    # Deliberate divergence: the package gives this refusal its own exit code so
    # callers (herdr-orq) no longer match stderr text; the frozen script exits 1.
    assert proc.returncode == (1 if implementation.name == "snapshot" else EXIT_ALREADY_ARMED)
    assert "flow already armed (demo-dev-feat-x, demo-qa-feat-x, demo-rev-feat-x)" in proc.stderr
    assert sandbox.calls() == agent_gets("demo-dev-feat-x", "demo-qa-feat-x", "demo-rev-feat-x")


def test_arm_branch_key_over_32_chars_is_refused_without_calling_herdr(sandbox: Sandbox) -> None:
    proc = sandbox.run("arm", "demo@" + "x" * 30, "--dry-run")

    assert proc.returncode == 1
    assert "exceed herdr's 32-char limit" in proc.stderr
    assert sandbox.calls() == []


def test_arm_cwd_and_workspace_id_must_come_together(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "get"], **AGENT_GET_MISSING)

    proc = sandbox.run("arm", "demo", "--cwd", "/x", "--dry-run")

    assert proc.returncode == 1
    assert "--cwd and --workspace-id must be given together" in proc.stderr


def test_arm_dry_run_explicit_worktree_split_plan(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "get"], **AGENT_GET_MISSING)

    proc = sandbox.run("arm", "demo#2", "--cwd", "/wt", "--workspace-id", "w9", "--dry-run")

    assert json.loads(proc.stdout) == {
        "would_split": "w9",
        "cwd": "/wt",
        "agents": {"developer": "demo-dev-2", "qa": "demo-qa-2", "review": "demo-rev-2"},
        "kind": "pi",
        "existing_agents": [],
    }


def test_down_dry_run_closes_only_this_flows_live_agents(sandbox: Sandbox) -> None:
    sandbox.respond(
        "herdr",
        ["agent", "list"],
        stdout=json.dumps(
            {
                "result": {
                    "agents": [
                        {"name": "demo-dev", "pane_id": "p1"},
                        {"name": "demo-dev-2", "pane_id": "p2"},
                        {"name": "demo-rev", "pane_id": "p3"},
                    ]
                }
            }
        ),
    )

    proc = sandbox.run("down", "demo", "--dry-run")

    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {
        "would_close_panes": {"demo-dev": "p1", "demo-rev": "p3"},
        "agents": ["demo-dev", "demo-qa", "demo-rev"],
        "reset_state": True,
    }
    assert sandbox.calls() == [["agent", "list"]]


def test_down_reports_unreachable_herdr_as_exit_5(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "list"], rc=1, stderr="socket not found")

    proc = sandbox.run("down", "demo", "--dry-run")

    assert proc.returncode == 5
    assert proc.stderr == "herdr-flow: herdr agent list failed: socket not found\n"

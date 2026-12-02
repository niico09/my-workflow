"""``herdr-flow arm --agent-suffix`` (packaged CLI only): short, persisted agent names.

A flow armed with a suffix drives ``<worker>-<suffix>`` and ``<gate>-<suffix>``
instead of names built from its branch, and every later command for that key reads
the suffix back from the flow state, so a long descriptive branch never hits herdr's
32-char agent-name limit.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from support.sandbox import PACKAGE_COMMAND, Sandbox

if TYPE_CHECKING:
    from pathlib import Path

LONG_KEY = "demo@acme-123-a-very-long-descriptive-branch-name"
SUFFIXED = ["demo-dev-123t1", "demo-qa-123t1", "demo-rev-123t1"]


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path, PACKAGE_COMMAND)


def answer_split_arm(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "get"], rc=1, stderr="agent_not_found")
    sandbox.respond(
        "herdr", ["pane", "list"], stdout=json.dumps({"result": {"panes": [{"pane_id": "p1"}]}})
    )
    sandbox.respond(
        "herdr", ["pane", "split"], stdout=json.dumps({"result": {"pane": {"pane_id": "p2"}}})
    )
    sandbox.respond("herdr", ["pane", "rename"])
    sandbox.respond("herdr", ["agent", "start"])
    sandbox.respond("systemctl", [])
    sandbox.respond("systemd-run", [])


def arm_split(sandbox: Sandbox, key: str, *extra: str) -> Any:
    checkout = sandbox.git_repo("wt")
    return sandbox.run("arm", key, "--cwd", str(checkout), "--workspace-id", "w1", *extra)


def persist_suffix(sandbox: Sandbox, key: str, suffix: str) -> None:
    state = sandbox.flow_dir(key)
    state.mkdir(parents=True, exist_ok=True)
    (state / "agent_suffix").write_text(f"{suffix}\n", encoding="utf-8")


def test_arm_starts_suffixed_agents_and_persists_the_suffix(sandbox: Sandbox) -> None:
    answer_split_arm(sandbox)

    proc = arm_split(sandbox, LONG_KEY, "--agent-suffix", "123t1")

    assert proc.returncode == 0, proc.stderr
    started = [call[2] for call in sandbox.calls("herdr") if call[:2] == ["agent", "start"]]
    assert started == SUFFIXED
    stored = sandbox.flow_dir(LONG_KEY) / "agent_suffix"
    assert stored.read_text(encoding="utf-8") == "123t1\n"


def test_dry_run_shows_suffixed_agents_and_persists_nothing(sandbox: Sandbox) -> None:
    checkout = sandbox.git_repo("wt")

    proc = sandbox.run(
        "arm",
        LONG_KEY,
        "--dry-run",
        "--cwd",
        str(checkout),
        "--workspace-id",
        "w1",
        "--agent-suffix",
        "123t1",
    )

    assert proc.returncode == 0, proc.stderr
    assert sorted(json.loads(proc.stdout)["agents"].values()) == sorted(SUFFIXED)
    assert not (sandbox.flow_dir(LONG_KEY) / "agent_suffix").exists()


@pytest.mark.parametrize("suffix", ["Bad", "12-t1", "", "a_b"])
def test_a_suffix_outside_lowercase_alphanumerics_is_refused(sandbox: Sandbox, suffix: str) -> None:
    proc = sandbox.run("arm", LONG_KEY, "--dry-run", "--agent-suffix", suffix)

    assert proc.returncode == 1
    assert f"agent suffix {suffix!r}" in proc.stderr
    assert sandbox.calls() == []


def test_a_suffix_past_the_name_limit_is_refused(sandbox: Sandbox) -> None:
    # demo-rev (8) + '-' + 24 = 33 > 32
    proc = sandbox.run("arm", LONG_KEY, "--dry-run", "--agent-suffix", "a" * 24)

    assert proc.returncode == 1
    assert "32-char limit" in proc.stderr


def test_a_parent_takes_no_agent_suffix(sandbox: Sandbox) -> None:
    proc = sandbox.run("arm", "acme", "--dry-run", "--agent-suffix", "x1")

    assert proc.returncode == 1
    assert "--agent-suffix applies to repo flows" in proc.stderr


def test_later_commands_resolve_the_persisted_suffix(sandbox: Sandbox) -> None:
    persist_suffix(sandbox, LONG_KEY, "123t1")
    sandbox.respond("herdr", ["agent", "list"], stdout=json.dumps({"result": {"agents": []}}))

    down = sandbox.run("down", LONG_KEY, "--dry-run")
    status = sandbox.run("status", LONG_KEY)
    wait = sandbox.run("wait", LONG_KEY, "--until", "pr", "--timeout", "0", "--json")
    review = sandbox.run("review", LONG_KEY, "--dry-run")

    assert down.returncode == 0, down.stderr
    assert json.loads(down.stdout)["agents"] == SUFFIXED
    assert "0/2" in status.stdout, status.stdout
    assert wait.returncode == 7, wait.stderr
    assert json.loads(wait.stdout)["state"] == "timeout"
    assert "32-char" not in review.stderr


def test_without_a_persisted_suffix_a_long_branch_still_breaks_the_limit(
    sandbox: Sandbox,
) -> None:
    proc = sandbox.run("down", LONG_KEY, "--dry-run")

    assert proc.returncode == 1
    assert "32-char limit" in proc.stderr


def test_re_arming_without_the_option_keeps_the_persisted_suffix(sandbox: Sandbox) -> None:
    persist_suffix(sandbox, LONG_KEY, "123t1")
    checkout = sandbox.git_repo("wt")

    proc = sandbox.run("arm", LONG_KEY, "--dry-run", "--cwd", str(checkout), "--workspace-id", "w1")

    assert proc.returncode == 0, proc.stderr
    assert sorted(json.loads(proc.stdout)["agents"].values()) == sorted(SUFFIXED)


def test_a_suffix_held_by_another_live_flow_of_the_repo_is_refused(sandbox: Sandbox) -> None:
    persist_suffix(sandbox, "demo@other-branch", "123t1")
    sandbox.respond("herdr", ["agent", "get", "demo-dev-123t1"], stdout="{}")
    sandbox.respond("herdr", ["agent", "get"], rc=1, stderr="agent_not_found")

    proc = sandbox.run("arm", LONG_KEY, "--dry-run", "--agent-suffix", "123t1")

    assert proc.returncode == 1
    assert "agent suffix '123t1' is in use by live flow 'demo@other-branch'" in proc.stderr


def test_a_suffix_held_by_a_dead_flow_may_be_reused(sandbox: Sandbox) -> None:
    persist_suffix(sandbox, "demo@other-branch", "123t1")
    answer_split_arm(sandbox)

    proc = arm_split(sandbox, LONG_KEY, "--agent-suffix", "123t1")

    assert proc.returncode == 0, proc.stderr

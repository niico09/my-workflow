"""Hard delivery controls (packaged CLI only): the card key and the OPEN PR are code, not prompt.

``arm`` refuses a branch without the repo's card key; the watcher accepts a discovered PR
only when it is OPEN and its title carries the key; ``accept-delivery`` is the owner's
explicit way through for a PR they merged themselves.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from support.sandbox import PACKAGE_COMMAND, Sandbox

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli import _legacy_flow
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.shared.ports.herdr import HerdrError

if TYPE_CHECKING:
    from pathlib import Path

KEY = "demo@acme-45-login"
URL = "https://example.invalid/pr/45"
REPO: dict[str, Any] = {"name": KEY, "base": "demo", "instance": ""}


def with_prefix(sandbox: Sandbox, prefix: str | None = "ACME") -> None:
    config = json.loads(sandbox.config_path.read_text(encoding="utf-8"))
    if prefix:
        config["repos"]["demo"]["commit_key_prefix"] = prefix
    sandbox.write_config(config)


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path, PACKAGE_COMMAND)


def test_arm_refuses_a_branch_without_the_card_key_before_touching_herdr(
    sandbox: Sandbox,
) -> None:
    with_prefix(sandbox)

    proc = sandbox.run("arm", "demo@feat/login", "--dry-run")

    assert proc.returncode == EXIT_USAGE
    assert "no tiene la key ACME-<número>" in proc.stderr
    assert "demo@acme-45-login" in proc.stderr
    assert sandbox.calls() == []


def test_arm_accepts_a_branch_that_carries_the_key(sandbox: Sandbox) -> None:
    with_prefix(sandbox)
    sandbox.respond("herdr", ["agent", "get"], rc=1, stderr="agent_not_found")
    sandbox.respond(
        "herdr",
        ["worktree", "list"],
        stdout=json.dumps({"result": {"worktrees": []}}),
    )

    proc = sandbox.run("arm", KEY, "--dry-run")

    assert proc.returncode == EXIT_OK, proc.stderr
    assert json.loads(proc.stdout)["would_create_worktree"] == "acme-45-login"


def test_arm_does_not_require_a_key_from_a_repo_that_configures_none(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "get"], rc=1, stderr="agent_not_found")
    sandbox.respond("herdr", ["worktree", "list"], stdout=json.dumps({"result": {"worktrees": []}}))

    proc = sandbox.run("arm", "demo@feat/login", "--dry-run")

    assert proc.returncode == EXIT_OK, proc.stderr


class Watching:
    """The pieces `check_awaited_delivery` touches, with `gh` and herdr faked."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.state = FilesystemFlowState(tmp_path, KEY)
        self.state.ensure()
        self.state.branch_file.write_text("acme-45-login\n", encoding="utf-8")
        self.state.awaiting_file.write_text("1\n", encoding="utf-8")
        self.pr: dict[str, str] | None = {"url": URL, "state": "OPEN"}
        self.title: str | None = "ACME-45: login"
        self.notes: list[tuple[str, str]] = []
        self.logs: list[str] = []
        monkeypatch.setattr(_legacy_flow, "sync_flow_branch", lambda _state: "acme-45-login")
        monkeypatch.setattr(_legacy_flow, "flow_pr", lambda _state, _repo: self.pr)
        monkeypatch.setattr(_legacy_flow, "flow_dir", lambda _state, _repo: str(tmp_path))
        monkeypatch.setattr(_legacy_flow, "gh_json", self._gh_json)
        monkeypatch.setattr(_legacy_flow.HERDR, "notify", lambda t, b: self.notes.append((t, b)))

    def _gh_json(self, _cwd: str, *_args: str) -> dict[str, str] | None:
        return None if self.title is None else {"title": self.title}

    def run(self, prefix: str = "ACME") -> None:
        config = {"repos": {"demo": {"commit_key_prefix": prefix}}}
        _legacy_flow.check_awaited_delivery(config, REPO, self.state, self.logs.append)


@pytest.fixture
def watching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Watching:
    return Watching(tmp_path, monkeypatch)


def test_an_open_pr_with_the_key_ends_the_wait_for_delivery(watching: Watching) -> None:
    watching.run()

    assert not watching.state.awaiting_pr()
    assert watching.state.delivery_issue() is None
    assert watching.notes == []


def test_a_title_without_the_key_keeps_waiting_and_tells_the_owner_once(
    watching: Watching,
) -> None:
    watching.title = "login page"

    watching.run()
    watching.run()

    assert watching.state.awaiting_pr()
    issue = watching.state.delivery_issue()
    assert issue is not None
    assert f'gh pr edit {URL} --title "ACME-45: <resumen>"' in issue
    assert len(watching.notes) == 1


def test_fixing_the_title_lets_the_next_cycle_accept_the_pr(watching: Watching) -> None:
    watching.title = "login page"
    watching.run()

    watching.title = "ACME-45: login page"
    watching.run()

    assert not watching.state.awaiting_pr()
    assert watching.state.delivery_issue() is None


def test_a_merged_pr_is_not_a_delivery_until_the_owner_accepts_it(
    watching: Watching,
) -> None:
    watching.pr = {"url": URL, "state": "MERGED"}

    watching.run()

    assert watching.state.awaiting_pr()
    assert f"herdr-flow accept-delivery {KEY}" in (watching.state.delivery_issue() or "")

    watching.state.accept_delivery(URL)
    watching.run()

    assert not watching.state.awaiting_pr()


def test_an_unreadable_title_is_retried_silently(watching: Watching) -> None:
    watching.title = None

    watching.run()

    assert watching.state.awaiting_pr()
    assert watching.notes == []


def test_a_repo_without_a_key_only_needs_the_pr_to_be_open(watching: Watching) -> None:
    watching.title = "no key anywhere"

    watching.run(prefix="")

    assert not watching.state.awaiting_pr()


def test_a_failing_notification_does_not_kill_the_watcher(
    watching: Watching, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_title: str, _body: str) -> None:
        raise HerdrError("herdr is down")

    monkeypatch.setattr(_legacy_flow.HERDR, "notify", boom)
    watching.title = "login page"

    watching.run()

    assert any("no pude notificar" in line for line in watching.logs)


def test_accept_delivery_confirms_the_pr_the_flow_found(sandbox: Sandbox) -> None:
    with_prefix(sandbox)
    flow = sandbox.flow_dir(KEY)
    flow.mkdir(parents=True)
    (flow / "pr_url").write_text(f"{URL}\n", encoding="utf-8")
    (flow / "awaiting_pr").write_text("1\n", encoding="utf-8")
    (flow / "delivery_issue").write_text("merged\n", encoding="utf-8")

    proc = sandbox.run("accept-delivery", KEY)

    assert proc.returncode == EXIT_OK, proc.stderr
    assert URL in proc.stdout
    assert not (flow / "awaiting_pr").exists()
    assert not (flow / "delivery_issue").exists()
    assert (flow / "delivery_accepted").read_text(encoding="utf-8").strip() == URL


def test_accept_delivery_without_a_known_pr_says_what_to_wait_for(sandbox: Sandbox) -> None:
    proc = sandbox.run("accept-delivery", KEY)

    assert proc.returncode == EXIT_USAGE
    assert "herdr-flow wait <key> --until pr" in proc.stderr


def deliver(watching: Watching, monkeypatch: pytest.MonkeyPatch, prefix: str = "ACME") -> None:
    """Run `deliver` for a flow whose PR already exists (no awaiting marker beforehand)."""
    config = {"repos": {"demo": {"commit_key_prefix": prefix}}}
    monkeypatch.setattr(_legacy_flow, "load_config", lambda _path: config)
    monkeypatch.setattr(_legacy_flow, "delivery_prompt", lambda *_args: "deliver now")
    watching.state.awaiting_file.unlink()
    _legacy_flow.deliver(
        SimpleNamespace(config="flow.json"),
        REPO,
        watching.state,
        "abc",
        watching.logs.append,
        lambda _text: None,
    )


def test_a_merged_pr_that_already_exists_at_delivery_time_is_not_a_delivery(
    watching: Watching, monkeypatch: pytest.MonkeyPatch
) -> None:
    watching.pr = {"url": URL, "state": "MERGED"}

    deliver(watching, monkeypatch)

    assert watching.state.awaiting_pr()
    assert f"herdr-flow accept-delivery {KEY}" in (watching.state.delivery_issue() or "")
    assert len(watching.notes) == 1


def test_an_existing_pr_without_the_key_in_its_title_is_not_a_delivery(
    watching: Watching, monkeypatch: pytest.MonkeyPatch
) -> None:
    watching.title = "login page"

    deliver(watching, monkeypatch)

    assert watching.state.awaiting_pr()
    assert f"gh pr edit {URL}" in (watching.state.delivery_issue() or "")


def test_an_existing_open_pr_with_the_key_is_still_the_delivery(
    watching: Watching, monkeypatch: pytest.MonkeyPatch
) -> None:
    deliver(watching, monkeypatch)

    assert not watching.state.awaiting_pr()
    assert watching.state.delivery_issue() is None


def test_reset_forgets_the_previous_tasks_delivery_issue_and_acceptance(
    watching: Watching,
) -> None:
    watching.state.save_delivery_issue("merged")
    watching.state.delivery_accepted_file.write_text(f"{URL}\n", encoding="utf-8")

    _legacy_flow.reset_state(watching.state)

    assert watching.state.delivery_issue() is None
    assert watching.state.accepted_delivery() is None


def test_accept_delivery_refuses_when_no_delivery_is_pending(sandbox: Sandbox) -> None:
    flow = sandbox.flow_dir(KEY)
    flow.mkdir(parents=True)
    (flow / "pr_url").write_text(f"{URL}\n", encoding="utf-8")

    proc = sandbox.run("accept-delivery", KEY)

    assert proc.returncode == EXIT_USAGE
    assert "nothing to accept" in proc.stderr
    assert not (flow / "delivery_accepted").exists()

"""``herdr-flow arm --task-file`` (packaged CLI only): validate, store, deliver once."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from support.sandbox import PACKAGE_COMMAND, Sandbox

from herdr_kit.cli import _legacy_flow as flow
from herdr_kit.shared.ports.herdr import AgentInfo, CommandOutcome

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

TASK = "# Login\n\nAdd the login form.\n"


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path, PACKAGE_COMMAND)


def write_task(sandbox: Sandbox, text: str = TASK) -> Path:
    path = sandbox.root / "task.md"
    path.write_text(text, encoding="utf-8")
    return path


def answer_split_arm(sandbox: Sandbox) -> None:
    """Canned herdr/systemd answers for a non-dry-run ``arm --cwd --workspace-id``."""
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


def arm_split(sandbox: Sandbox, *extra: str) -> Any:
    checkout = sandbox.git_repo("wt")
    return sandbox.run("arm", "demo", "--cwd", str(checkout), "--workspace-id", "w1", *extra)


def test_missing_task_file_is_a_usage_error_before_any_herdr_call(sandbox: Sandbox) -> None:
    missing = sandbox.root / "nope.md"

    proc = sandbox.run("arm", "demo", "--dry-run", "--task-file", str(missing))

    assert proc.returncode == 1
    assert proc.stderr == f"herdr-flow: task file not found: {missing}\n"
    assert sandbox.calls() == []


def test_blank_task_file_is_a_usage_error(sandbox: Sandbox) -> None:
    path = write_task(sandbox, " \n\t\n")

    proc = sandbox.run("arm", "demo", "--dry-run", "--task-file", str(path))

    assert proc.returncode == 1
    assert proc.stderr == f"herdr-flow: task file is empty: {path}\n"


def test_a_parent_takes_no_task_file(sandbox: Sandbox) -> None:
    proc = sandbox.run("arm", "acme", "--dry-run", "--task-file", str(write_task(sandbox)))

    assert proc.returncode == 1
    assert "--task-file applies to repo flows, not to parent 'acme'" in proc.stderr


def test_a_layout_flow_without_path_cannot_deliver_a_task(sandbox: Sandbox) -> None:
    config = json.loads(sandbox.config_path.read_text(encoding="utf-8"))
    del config["repos"]["demo"]["path"]
    sandbox.write_config(config)

    proc = sandbox.run("arm", "demo", "--dry-run", "--task-file", str(write_task(sandbox)))

    assert proc.returncode == 1
    assert "repo 'demo' has no 'path'" in proc.stderr


def test_arm_stores_the_task_in_the_flow_state(sandbox: Sandbox) -> None:
    answer_split_arm(sandbox)

    proc = arm_split(sandbox, "--task-file", str(write_task(sandbox)))

    assert proc.returncode == 0, proc.stderr
    assert (sandbox.flow_dir("demo") / "task.md").read_text(encoding="utf-8") == TASK


def test_arm_without_task_file_issues_the_same_herdr_calls_and_clears_an_old_task(
    sandbox: Sandbox,
) -> None:
    answer_split_arm(sandbox)
    old = sandbox.flow_dir("demo") / "task.md"
    old.parent.mkdir(parents=True)
    old.write_text("old task", encoding="utf-8")

    proc = arm_split(sandbox)

    assert proc.returncode == 0, proc.stderr
    assert not old.exists()
    herdr = sandbox.calls("herdr")
    assert [call[:2] for call in herdr] == [
        *[["agent", "get"]] * 3,
        ["pane", "list"],
        ["pane", "split"],
        ["pane", "split"],
        *[["pane", "rename"]] * 3,
        *[["agent", "get"], ["agent", "start"]] * 3,
    ]


class FakeHerdr:
    """Just enough HerdrClient for one watcher run: idle once, then gone."""

    def __init__(self) -> None:
        self.prompts: list[tuple[str, str]] = []
        self._answers: Iterator[AgentInfo | None] = iter([AgentInfo("idle", None, 1), *[None] * 6])

    def agent_info(self, name: str) -> AgentInfo | None:
        return next(self._answers)

    def prompt_agent(self, name: str, text: str, timeout_ms: int) -> CommandOutcome:
        self.prompts.append((name, text))
        return CommandOutcome(0, "")

    def notify(self, title: str, body: str) -> None:
        raise AssertionError("no notification expected")


@pytest.mark.parametrize("task", [None, TASK])
def test_the_watcher_sends_the_contract_and_the_task_once(
    sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch, task: str | None
) -> None:
    herdr = FakeHerdr()
    monkeypatch.setattr(flow, "HERDR", herdr)
    monkeypatch.setattr(flow.time, "sleep", lambda _seconds: None)
    state = sandbox.flow_dir("demo")
    state.mkdir(parents=True)
    if task is not None:
        (state / "task.md").write_text(task, encoding="utf-8")
    argv = ["--config", str(sandbox.config_path), "--state-dir", str(sandbox.state_dir)]

    assert flow.main([*argv, "watch", "demo"]) == 0

    contract = flow.DEVELOPER_CONTRACT.format(key="demo")
    expected = (
        f"[Herdr flow] {contract} Respondé solo 'ok' y terminá el turno."
        if task is None
        else f"[Herdr flow] {contract}\n\n=== task ===\n{task.strip()}"
    )
    notes = "Notas de implementación: si durante la implementación tenés que apartarte de la task"
    assert len(herdr.prompts) == 1
    agent, message = herdr.prompts[0]
    assert agent == "demo-dev"
    assert message.startswith(expected + "\n\n" + notes)
    assert str(state / "implementation-notes.md") in message
    assert (state / "contract_sent").exists()

"""HerdrCli against a fake process runner: exact argv out, typed results in."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.herdr_cli import HerdrCli
from herdr_kit.adapters.process import ProcessResult
from herdr_kit.shared.ports.herdr import (
    AgentEntry,
    AgentInfo,
    HerdrError,
    OpenedWorktree,
    Pane,
    Workspace,
    Worktree,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


@dataclass
class FakeRunner:
    """Answers every call with the next queued result and records the argv."""

    answers: list[ProcessResult] = field(default_factory=list)
    calls: list[list[str]] = field(default_factory=list)
    missing_binary: bool = False

    def __call__(self, argv: Sequence[str]) -> ProcessResult:
        self.calls.append(list(argv))
        if self.missing_binary:
            raise FileNotFoundError(argv[0])
        return self.answers.pop(0)

    def ok(self, result: object) -> FakeRunner:
        self.answers.append(ProcessResult(0, json.dumps({"result": result}), ""))
        return self

    def fail(self, stderr: str = "", stdout: str = "", rc: int = 1) -> FakeRunner:
        self.answers.append(ProcessResult(rc, stdout, stderr))
        return self

    def raw(self, stdout: str) -> FakeRunner:
        self.answers.append(ProcessResult(0, stdout, ""))
        return self


def test_a_missing_binary_is_a_herdr_error() -> None:
    client = HerdrCli(FakeRunner(missing_binary=True))

    with pytest.raises(HerdrError, match="the herdr binary is not on PATH"):
        client.list_workspaces()


def test_a_failed_query_names_the_command_and_herdr_s_reason() -> None:
    client = HerdrCli(FakeRunner().fail(stderr=" boom \n"))

    with pytest.raises(HerdrError, match=r"^herdr workspace list failed: boom$"):
        client.list_workspaces()


def test_stdout_is_the_reason_when_stderr_is_empty() -> None:
    client = HerdrCli(FakeRunner().fail(stdout="from stdout"))

    with pytest.raises(HerdrError, match=r"^herdr agent list failed: from stdout$"):
        client.list_agents()


@pytest.mark.parametrize("stdout", ["not json", "[]", '{"result": []}', '{"result": {}}'])
def test_unparsable_output_is_a_herdr_error(stdout: str) -> None:
    client = HerdrCli(FakeRunner().raw(stdout))

    with pytest.raises(HerdrError, match=r"^herdr worktree list: unparsable output$"):
        client.list_worktrees("/repo")


def test_list_workspaces_reads_ids_and_labels() -> None:
    runner = FakeRunner().ok(
        {"workspaces": [{"workspace_id": "w1", "label": "Demo"}, {"workspace_id": "w2"}]}
    )

    assert HerdrCli(runner).list_workspaces() == [Workspace("w1", "Demo"), Workspace("w2", None)]
    assert runner.calls == [["herdr", "workspace", "list"]]


def test_list_worktrees_reads_branch_path_and_linkage() -> None:
    runner = FakeRunner().ok(
        {"worktrees": [{"branch": "feat/x", "path": "/wt", "is_linked_worktree": True}, {}]}
    )

    assert HerdrCli(runner).list_worktrees("/repo") == [
        Worktree("feat/x", "/wt", is_linked=True),
        Worktree(None, None, is_linked=False),
    ]
    assert runner.calls == [["herdr", "worktree", "list", "--cwd", "/repo"]]


def test_agent_exists_only_looks_at_the_exit_code() -> None:
    runner = FakeRunner().raw("{}").fail(stderr="agent_not_found")
    client = HerdrCli(runner)

    assert client.agent_exists("a")
    assert not client.agent_exists("b")
    assert runner.calls == [["herdr", "agent", "get", "a"], ["herdr", "agent", "get", "b"]]


@pytest.mark.parametrize(
    "result",
    [
        {"agent": {"agent_status": "idle", "completion_seq": 4}},
        {"agent_status": "idle", "completion_seq": 4},
    ],
)
def test_agent_info_reads_a_nested_or_flat_agent(result: object) -> None:
    info = HerdrCli(FakeRunner().ok(result)).agent_info("dev")

    assert info == AgentInfo(agent_status="idle", status=None, completion_seq=4)


def test_agent_info_falls_back_to_the_older_status_field() -> None:
    info = HerdrCli(FakeRunner().ok({"status": "done"})).agent_info("dev")

    assert info is not None
    assert info.effective_status == "done"


@pytest.mark.parametrize("runner", [FakeRunner().fail(), FakeRunner().raw("garbage")])
def test_agent_info_is_none_when_the_agent_is_gone_or_unreadable(runner: FakeRunner) -> None:
    assert HerdrCli(runner).agent_info("dev") is None


def test_list_agents_keeps_rows_without_a_pane() -> None:
    runner = FakeRunner().ok({"agents": [{"name": "a", "pane_id": "p1"}, {"name": "b"}]})

    assert HerdrCli(runner).list_agents() == [AgentEntry("a", "p1"), AgentEntry("b", None)]


def test_prompt_agent_waits_with_the_timeout_and_reports_failure() -> None:
    runner = FakeRunner().fail(stderr="agent_blocked\n", rc=2)

    outcome = HerdrCli(runner).prompt_agent("dev", "hola", 5000)

    assert runner.calls == [
        ["herdr", "agent", "prompt", "dev", "hola", "--wait", "--timeout", "5000"]
    ]
    assert (outcome.ok, outcome.returncode, outcome.detail) == (False, 2, "agent_blocked")


def test_start_agent_argv() -> None:
    runner = FakeRunner().raw("")

    assert HerdrCli(runner).start_agent("dev", "pi", "p1").ok
    assert runner.calls == [["herdr", "agent", "start", "dev", "--kind", "pi", "--pane", "p1"]]


@pytest.mark.parametrize(
    ("create", "trust", "command", "extra"),
    [(True, False, "create", []), (False, True, "open", ["--trust-repository"])],
)
def test_open_worktree_argv_and_result(
    *, create: bool, trust: bool, command: str, extra: list[str]
) -> None:
    runner = FakeRunner().ok(
        {
            "workspace": {"workspace_id": "w9"},
            "worktree": {"path": "/wt/x"},
            "root_pane": {"pane_id": "p9"},
        }
    )

    opened = HerdrCli(runner).open_worktree("/repo", "feat/x", "demo@x", create=create, trust=trust)

    assert opened == OpenedWorktree("w9", "/wt/x", "p9")
    assert runner.calls == [
        [
            "herdr",
            "worktree",
            command,
            "--cwd",
            "/repo",
            "--branch",
            "feat/x",
            "--label",
            "demo@x",
            "--no-focus",
            *extra,
        ]
    ]


def test_open_worktree_unparsable_names_the_subcommand() -> None:
    client = HerdrCli(FakeRunner().ok({"workspace": {}}))

    with pytest.raises(HerdrError, match=r"^herdr worktree open: unparsable output$"):
        client.open_worktree("/repo", "b", "l", create=False, trust=False)


def test_split_pane_returns_the_new_pane_id() -> None:
    runner = FakeRunner().ok({"pane": {"pane_id": "p2"}})

    assert HerdrCli(runner).split_pane("p1", "right", 0.66, "/wt") == "p2"
    assert runner.calls == [
        [
            "herdr",
            "pane",
            "split",
            "p1",
            "--direction",
            "right",
            "--ratio",
            "0.66",
            "--cwd",
            "/wt",
            "--no-focus",
        ]
    ]


def test_split_pane_without_a_pane_id_says_so() -> None:
    with pytest.raises(HerdrError, match=r"^herdr pane split: no pane id in output$"):
        HerdrCli(FakeRunner().ok({})).split_pane("p1", "down", 0.5, "/wt")


def test_get_pane_is_none_on_failure_and_typed_on_success() -> None:
    runner = FakeRunner().fail().ok({"pane": {"pane_id": "p1", "label": "dev", "tab_id": "t1"}})
    client = HerdrCli(runner)

    assert client.get_pane("p0") is None
    assert client.get_pane("p1") == Pane("p1", agent=None, label="dev", tab_id="t1")


def test_list_panes_requires_pane_ids() -> None:
    with pytest.raises(HerdrError, match=r"^herdr pane list: unparsable output$"):
        HerdrCli(FakeRunner().ok({"panes": [{"label": "x"}]})).list_panes("w1")


def test_move_pane_to_new_tab_returns_pane_and_tab() -> None:
    runner = FakeRunner().ok(
        {"move_result": {"pane": {"pane_id": "p5"}, "created_tab": {"tab_id": "t5"}}}
    )

    assert HerdrCli(runner).move_pane_to_new_tab("p1", "w1", "demo@x") == ("p5", "t5")
    assert runner.calls == [
        [
            "herdr",
            "pane",
            "move",
            "p1",
            "--new-tab",
            "--workspace",
            "w1",
            "--label",
            "demo@x",
            "--no-focus",
        ]
    ]


def test_close_commands_report_herdr_s_reason() -> None:
    runner = FakeRunner().fail(stderr="workspace_not_found").raw("")
    client = HerdrCli(runner)

    assert client.close_workspace("w1").detail == "workspace_not_found"
    assert client.close_pane("p1").ok
    assert runner.calls == [["herdr", "workspace", "close", "w1"], ["herdr", "pane", "close", "p1"]]


def test_rename_pane_ignores_failure() -> None:
    runner = FakeRunner().fail()

    HerdrCli(runner).rename_pane("p1", "qa")

    assert runner.calls == [["herdr", "pane", "rename", "p1", "qa"]]


def test_notify_is_best_effort_even_without_the_binary() -> None:
    runner = FakeRunner(missing_binary=True)

    HerdrCli(runner).notify("title", "body")

    assert runner.calls == [
        ["herdr", "notification", "show", "title", "--body", "body", "--sound", "request"]
    ]

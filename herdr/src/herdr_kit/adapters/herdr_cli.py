"""HerdrClient over the ``herdr`` command line.

Every query follows one shape: run ``herdr <args>``, require exit code 0, parse stdout
as JSON and read its ``result`` object. :meth:`HerdrCli._query` is that shape, once;
each method only says which argv to run and how to read the result.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast

from herdr_kit.adapters.process import run_process
from herdr_kit.shared.ports.herdr import (
    AgentEntry,
    AgentInfo,
    CommandOutcome,
    HerdrError,
    OpenedWorktree,
    Pane,
    Workspace,
    Worktree,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from herdr_kit.adapters.process import ProcessResult, ProcessRunner

type _Json = Mapping[str, object]


class _UnparsableError(Exception):
    """herdr answered with output that does not have the expected shape."""


def _detail(proc: ProcessResult) -> str:
    return (proc.stderr or proc.stdout or "").strip()


def _obj(value: object) -> _Json:
    if not isinstance(value, dict):
        raise _UnparsableError
    return cast("_Json", value)


def _list(value: object) -> list[_Json]:
    if not isinstance(value, list):
        raise _UnparsableError
    return [_obj(item) for item in cast("list[object]", value)]


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise _UnparsableError
    return value


def _opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _agent_info(result: _Json) -> AgentInfo:
    agent = _obj(result.get("agent", result))
    return AgentInfo(
        agent_status=_opt_str(agent.get("agent_status")),
        status=_opt_str(agent.get("status")),
        completion_seq=agent.get("completion_seq"),
    )


def _moved_pane(result: _Json) -> tuple[str, str]:
    moved = _obj(result["move_result"])
    return _str(_obj(moved["pane"]).get("pane_id")), _str(_obj(moved["created_tab"]).get("tab_id"))


def _pane(raw: _Json) -> Pane:
    return Pane(
        pane_id=_str(raw.get("pane_id")),
        agent=_opt_str(raw.get("agent")),
        label=_opt_str(raw.get("label")),
        tab_id=_opt_str(raw.get("tab_id")),
    )


class HerdrCli:
    """:class:`~herdr_kit.shared.ports.herdr.HerdrClient` implemented with ``herdr``."""

    def __init__(self, runner: ProcessRunner = run_process) -> None:
        self._runner = runner

    # -- plumbing ----------------------------------------------------------- #

    def _run(self, args: list[str]) -> ProcessResult:
        try:
            return self._runner(["herdr", *args])
        except FileNotFoundError as exc:
            raise HerdrError("the herdr binary is not on PATH") from exc

    def _outcome(self, args: list[str]) -> CommandOutcome:
        proc = self._run(args)
        return CommandOutcome(proc.returncode, _detail(proc))

    def _query[T](
        self,
        args: list[str],
        what: str,
        parse: Callable[[_Json], T],
        *,
        unparsable: str | None = None,
    ) -> T:
        """``parse(json(stdout)["result"])`` of a successful ``herdr <args>``.

        Raises:
            HerdrError: ``herdr <what> failed: <detail>`` on a non-zero exit, or
                ``unparsable`` (default ``herdr <what>: unparsable output``) when stdout
                does not have the shape ``parse`` expects.
        """
        proc = self._run(args)
        if proc.returncode != 0:
            raise HerdrError(f"herdr {what} failed: {_detail(proc)}")
        try:
            return parse(_obj(_obj(json.loads(proc.stdout))["result"]))
        except (KeyError, json.JSONDecodeError, _UnparsableError) as exc:
            raise HerdrError(unparsable or f"herdr {what}: unparsable output") from exc

    # -- agents ------------------------------------------------------------- #

    def agent_exists(self, name: str) -> bool:
        return self._run(["agent", "get", name]).returncode == 0

    def agent_info(self, name: str) -> AgentInfo | None:
        try:
            return self._query(["agent", "get", name], "agent get", _agent_info)
        except HerdrError:
            return None

    def list_agents(self) -> list[AgentEntry]:
        return self._query(
            ["agent", "list"],
            "agent list",
            lambda result: [
                AgentEntry(_opt_str(row.get("name")), _opt_str(row.get("pane_id")))
                for row in _list(result["agents"])
            ],
        )

    def start_agent(self, name: str, kind: str, pane_id: str) -> CommandOutcome:
        return self._outcome(["agent", "start", name, "--kind", kind, "--pane", pane_id])

    def prompt_agent(self, name: str, text: str, timeout_ms: int) -> CommandOutcome:
        return self._outcome(
            ["agent", "prompt", name, text, "--wait", "--timeout", str(timeout_ms)]
        )

    # -- workspaces and worktrees ------------------------------------------ #

    def list_workspaces(self) -> list[Workspace]:
        return self._query(
            ["workspace", "list"],
            "workspace list",
            lambda result: [
                Workspace(_str(row.get("workspace_id")), _opt_str(row.get("label")))
                for row in _list(result["workspaces"])
            ],
        )

    def close_workspace(self, workspace_id: str) -> CommandOutcome:
        return self._outcome(["workspace", "close", workspace_id])

    def list_worktrees(self, cwd: str) -> list[Worktree]:
        return self._query(
            ["worktree", "list", "--cwd", cwd],
            "worktree list",
            lambda result: [
                Worktree(
                    branch=_opt_str(row.get("branch")),
                    path=_opt_str(row.get("path")),
                    is_linked=bool(row.get("is_linked_worktree")),
                )
                for row in _list(result["worktrees"])
            ],
        )

    def open_worktree(  # noqa: PLR0913 - mirrors the herdr CLI options one to one
        self,
        cwd: str,
        branch: str,
        label: str,
        *,
        create: bool,
        trust: bool,
        base: str | None = None,
    ) -> OpenedWorktree:
        command = "create" if create else "open"
        args = ["worktree", command, "--cwd", cwd, "--branch", branch, "--label", label]
        if base:
            args.extend(["--base", base])
        args.append("--no-focus")
        if trust:
            args.append("--trust-repository")
        return self._query(
            args,
            f"worktree {command}",
            lambda result: OpenedWorktree(
                workspace_id=_str(_obj(result["workspace"]).get("workspace_id")),
                path=_str(_obj(result["worktree"]).get("path")),
                root_pane_id=_str(_obj(result["root_pane"]).get("pane_id")),
            ),
        )

    # -- panes -------------------------------------------------------------- #

    def get_pane(self, pane_id: str) -> Pane | None:
        try:
            return self._query(
                ["pane", "get", pane_id], "pane get", lambda result: _pane(_obj(result["pane"]))
            )
        except HerdrError:
            return None

    def list_panes(self, workspace_id: str) -> list[Pane]:
        return self._query(
            ["pane", "list", "--workspace", workspace_id],
            "pane list",
            lambda result: [_pane(row) for row in _list(result["panes"])],
        )

    def split_pane(self, pane_id: str, direction: str, ratio: float, cwd: str) -> str:
        args = ["pane", "split", pane_id, "--direction", direction, "--ratio", str(ratio)]
        args += ["--cwd", cwd, "--no-focus"]
        return self._query(
            args,
            "pane split",
            lambda result: _str(_obj(result["pane"]).get("pane_id")),
            unparsable="herdr pane split: no pane id in output",
        )

    def rename_pane(self, pane_id: str, label: str) -> None:
        self._run(["pane", "rename", pane_id, label])

    def move_pane_to_new_tab(self, pane_id: str, workspace_id: str, label: str) -> tuple[str, str]:
        args = ["pane", "move", pane_id, "--new-tab", "--workspace", workspace_id]
        args += ["--label", label, "--no-focus"]
        return self._query(args, "pane move", _moved_pane)

    def close_pane(self, pane_id: str) -> CommandOutcome:
        return self._outcome(["pane", "close", pane_id])

    # -- the human ---------------------------------------------------------- #

    def notify(self, title: str, body: str) -> None:
        try:
            self._run(["notification", "show", title, "--body", body, "--sound", "request"])
        except HerdrError:
            return

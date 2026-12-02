"""FlowGateway over the ``herdr-flow`` command line.

* ``arm``: ``herdr-flow arm <key> --task-file <md> --agent-suffix <s> [--base <b>]
  [--trust-repository]``; exit 0 armed. herdr-flow reports agents that are already
  alive with its dedicated exit 12, which becomes :class:`FlowAlreadyArmedError`;
  everything else is a :class:`FlowGatewayError`. ``--trust-repository`` (herdr's
  persistent Git trust for the repository, not just this worktree) is passed only
  when the request asks for it.
* ``poll``: ``herdr-flow wait <key> --until pr --timeout 0 --json`` checks once:
  exit 0 PR open, 3 capped, 7 still developing.
* ``down``: ``herdr-flow down <key> [--keep-state]`` closes the flow's agents and its
  watcher (idempotent); any exit but 0 is a :class:`FlowGatewayError`.

``arm`` opens the worktree as a tab of the caller's herdr workspace, so it inherits
``HERDR_WORKSPACE_ID`` from this process's environment.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

from herdr_kit.adapters.process import run_process
from herdr_kit.orchestration.application.ports import (
    FlowAlreadyArmedError,
    FlowGatewayError,
    FlowState,
    FlowStatus,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from herdr_kit.adapters.process import CommandRunner, ProcessResult
    from herdr_kit.orchestration.application.ports import ArmRequest

SCRIPT = "herdr-flow"
ARM_TIMEOUT_S = 300.0
POLL_TIMEOUT_S = 60.0
DOWN_TIMEOUT_S = 120.0
_EXIT_OK, _EXIT_CAP, _EXIT_TIMEOUT, EXIT_ALREADY_ARMED = 0, 3, 7, 12
"""herdr-flow's exit codes (``herdr_kit.cli.exit_codes``; adapters may not import cli)."""
_POLL_STATES = {
    _EXIT_OK: FlowState.PR_OPEN,
    _EXIT_CAP: FlowState.CAPPED,
    _EXIT_TIMEOUT: FlowState.DEVELOPING,
}


def locate_herdr_flow(
    *, entry_point: str, path: str | None, interpreter: str | None = None
) -> tuple[str, ...]:
    """The ``herdr-flow`` script installed with the running one, else the one on ``path``.

    Looks next to ``entry_point`` (the console script that is running, symlinks
    resolved), then next to ``interpreter``, then on ``path``.

    Raises:
        FlowGatewayError: none was found.
    """
    for anchor in (entry_point, interpreter):
        if not anchor:
            continue
        candidate = Path(anchor).resolve().parent / SCRIPT
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return (str(candidate),)
    found = shutil.which(SCRIPT, path=path)
    if found is None:
        raise FlowGatewayError(f"{SCRIPT} not found next to {entry_point} nor on PATH")
    return (found,)


class HerdrFlowGateway:
    """:class:`~herdr_kit.orchestration.application.ports.FlowGateway` over the CLI."""

    def __init__(self, command: Sequence[str], *, runner: CommandRunner = run_process) -> None:
        self._command = tuple(command)
        self._runner = runner

    def arm(self, request: ArmRequest) -> None:
        argv = [
            *self._command,
            "arm",
            request.key,
            "--task-file",
            request.task_file,
            "--agent-suffix",
            request.agent_suffix,
        ]
        if request.base:
            argv += ["--base", request.base]
        if request.trust_repository:
            argv.append("--trust-repository")
        result = self._run(argv, ARM_TIMEOUT_S)
        if result.returncode == _EXIT_OK:
            return
        detail = _detail(result)
        if result.returncode == EXIT_ALREADY_ARMED:
            raise FlowAlreadyArmedError(detail)
        raise FlowGatewayError(f"{SCRIPT} arm {request.key}: exit {result.returncode}: {detail}")

    def poll(self, key: str) -> FlowStatus:
        argv = [*self._command, "wait", key, "--until", "pr", "--timeout", "0", "--json"]
        result = self._run(argv, POLL_TIMEOUT_S)
        state = _POLL_STATES.get(result.returncode)
        if state is None:
            raise FlowGatewayError(
                f"{SCRIPT} wait {key}: exit {result.returncode}: {_detail(result)}"
            )
        try:
            payload = cast("dict[str, object]", json.loads(result.stdout))
            round_ = payload["round"]
            pr_url = payload.get("pr_url")
            if not isinstance(round_, int) or not (pr_url is None or isinstance(pr_url, str)):
                raise TypeError("unexpected field types")
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise FlowGatewayError(f"{SCRIPT} wait {key}: unreadable answer: {exc}") from exc
        return FlowStatus(state, round_, pr_url if state is FlowState.PR_OPEN else None)

    def down(self, key: str, *, keep_state: bool) -> None:
        argv = [*self._command, "down", key]
        if keep_state:
            argv.append("--keep-state")
        result = self._run(argv, DOWN_TIMEOUT_S)
        if result.returncode != _EXIT_OK:
            raise FlowGatewayError(
                f"{SCRIPT} down {key}: exit {result.returncode}: {_detail(result)}"
            )

    def _run(self, argv: list[str], timeout_s: float) -> ProcessResult:
        try:
            return self._runner(argv, timeout_s=timeout_s)
        except FileNotFoundError as exc:
            raise FlowGatewayError(f"{SCRIPT} not found: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise FlowGatewayError(f"{SCRIPT} timed out after {timeout_s:g}s: {argv[1:3]}") from exc


def _detail(result: ProcessResult) -> str:
    return (result.stderr or result.stdout or "").strip()

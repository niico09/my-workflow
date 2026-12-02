"""QaStack over a qa-lab style harness: ``bash scripts/client-up.sh <client> --keep``.

* ``prepare`` rewrites ``manifests/<client>.json`` *in the harness worktree* (only
  ``repos.<be|fe>.local``) and refuses when a port the manifest declares already
  accepts connections: the harness would skip a busy service and reuse the dev stack
  behind it, testing other code.
* ``start`` runs the harness with ``--keep`` (its background services outlive it) and
  ``COMPOSE_PROJECT_NAME`` set to the run's project, so ``docker compose`` never
  adopts the containers of a dev stack started from the owner's checkout (same folder
  name). Ready means exit 0 and the harness's ``stack ready`` line. The whole output
  goes to the request's log file.
* ``stop`` does what the harness's own exit trap does without ``--keep``: for every
  ``<report_dir>/logs/*/*.pid``, ``pkill -TERM -P <pid>`` then ``kill <pid>``; then
  ``docker compose down -v`` for every compose service, scoped to the run's project.
"""

from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

from herdr_kit.adapters.process import captured_text, run_process
from herdr_kit.verification.application.ports import PortsBusyError, StackError
from herdr_kit.verification.domain.stack import (
    StackConfigError,
    compose_dirs,
    declared_ports,
    report_dir,
    rewrite_manifest,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from herdr_kit.adapters.process import CommandRunner, ProcessResult
    from herdr_kit.verification.application.ports import StackRequest

READY_MARK = "stack ready"
STOP_TIMEOUT_S = 120.0
_PORT_PROBE_S = 0.5


def tcp_port_busy(port: int) -> bool:
    """Whether something accepts connections on ``127.0.0.1:<port>``."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=_PORT_PROBE_S):
            return True
    except OSError:
        return False


class ClientUpStack:
    def __init__(
        self,
        runner: CommandRunner = run_process,
        *,
        port_busy: Callable[[int], bool] = tcp_port_busy,
    ) -> None:
        self._runner = runner
        self._port_busy = port_busy

    def prepare(self, request: StackRequest) -> None:
        manifest = self._manifest(request)
        try:
            rewritten = rewrite_manifest(manifest, request.locals)
        except StackConfigError as exc:
            raise StackError(f"{self._manifest_path(request)}: {exc}") from exc
        self._manifest_path(request).write_text(
            json.dumps(rewritten, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        busy = tuple(p for p in declared_ports(rewritten) if self._port_busy(p))
        if busy:
            raise PortsBusyError(busy)

    def start(self, request: StackRequest) -> None:
        argv = [
            "env",
            f"COMPOSE_PROJECT_NAME={request.project}",
            "bash",
            request.up_script,
            request.client,
            "--keep",
        ]
        try:
            result = self._runner(argv, cwd=request.harness_dir, timeout_s=request.timeout_s)
        except subprocess.TimeoutExpired as exc:
            _write_log(request, captured_text(exc.output), captured_text(exc.stderr))
            raise StackError(
                f"{request.up_script} not ready after {request.timeout_s:g}s "
                f"(log: {request.log_file})"
            ) from exc
        except FileNotFoundError as exc:
            raise StackError(f"cannot run {request.up_script}: {exc}") from exc
        _write_log(request, result.stdout, result.stderr)
        if result.returncode != 0:
            raise StackError(
                f"{request.up_script} exited {result.returncode}: {_tail(result)} "
                f"(log: {request.log_file})"
            )
        if READY_MARK not in result.stdout:
            raise StackError(
                f"{request.up_script} never reported '{READY_MARK}' (log: {request.log_file})"
            )

    def stop(self, request: StackRequest) -> list[str]:
        notes: list[str] = []
        logs = Path(self.logs_dir(request))
        for pid_file in sorted(logs.glob("*/*.pid")) if logs.is_dir() else ():
            pid = pid_file.read_text(encoding="utf-8").strip()
            if not pid.isdigit():
                notes.append(f"{pid_file}: not a pid")
                continue
            self._quiet(["pkill", "-TERM", "-P", pid], None)
            self._quiet(["kill", pid], None)
        try:
            manifest = self._manifest(request)
        except StackError as exc:
            return [*notes, f"cannot list compose services: {exc}"]
        for cwd in compose_dirs(manifest, request.locals):
            argv = ["env", f"COMPOSE_PROJECT_NAME={request.project}"]
            result = self._quiet([*argv, "docker", "compose", "down", "-v"], cwd)
            if result is not None:
                notes.append(f"docker compose down in {cwd}: {result}")
        return notes

    def logs_dir(self, request: StackRequest) -> str:
        try:
            folder = report_dir(self._manifest(request))
        except StackError:
            folder = ""
        return str(Path(request.harness_dir, folder, "logs"))

    def _quiet(self, argv: list[str], cwd: str | None) -> str | None:
        """Run a teardown command; the problem as text, ``None`` when it worked or the
        target was already gone (``kill`` of a dead pid)."""
        try:
            result = self._runner(argv, cwd=cwd, timeout_s=STOP_TIMEOUT_S)
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            return str(exc)
        if result.returncode == 0 or argv[0] in {"pkill", "kill"}:
            return None
        return (result.stderr or result.stdout or f"exit {result.returncode}").strip()

    def _manifest_path(self, request: StackRequest) -> Path:
        return Path(request.harness_dir, "manifests", f"{request.client}.json")

    def _manifest(self, request: StackRequest) -> dict[str, object]:
        path = self._manifest_path(request)
        try:
            document: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StackError(f"cannot read the QA manifest {path}: {exc}") from exc
        if not isinstance(document, dict):
            raise StackError(f"{path}: the QA manifest is not a JSON object")
        return cast("dict[str, object]", document)


def _write_log(request: StackRequest, stdout: str, stderr: str) -> None:
    log = Path(request.log_file)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(stdout + ("\n--- stderr ---\n" + stderr if stderr else ""), encoding="utf-8")


def _tail(result: ProcessResult, lines: int = 5) -> str:
    return " | ".join((result.stderr or result.stdout).strip().splitlines()[-lines:])

"""RunHolders over a pid file: ``<run dir>/orq.pid`` names the herdr-orq working on a run.

The record holds the pid and the process start time (``/proc/<pid>/stat`` field 22,
clock ticks since boot). A pid alone is not proof: once a holder exits, the kernel may
give its pid to an unrelated process, and ``down`` must never interrupt that one. A
record whose pid is dead, a zombie, or alive with another start time names no holder.

Linux only (``/proc``), like the rest of herdr-kit's process handling.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from herdr_kit.orchestration.domain.run import RunId

HOLDER_FILE = "orq.pid"
POLL_S = 0.1
_START_FIELD = 19
"""Index of ``starttime`` among the fields after the command name in ``/proc/<pid>/stat``
(field 22 of the whole line; the command name, in parentheses, may contain spaces)."""
_STATE_FIELD = 0


class RunHeldError(Exception):
    """Another live herdr-orq already works on this run."""


class PidFileRunHolders:
    """:class:`~herdr_kit.orchestration.application.ports.RunHolders`, plus the claim and
    release the working process makes."""

    def __init__(self, run_dir: Callable[[RunId], Path], *, proc: Path = Path("/proc")) -> None:
        self._run_dir = run_dir
        self._proc = proc

    def claim(self, run_id: RunId) -> None:
        """Record this process as the run's holder.

        Raises:
            RunHeldError: another live process holds it.
        """
        current = self.holder(run_id)
        if current is not None and current != os.getpid():
            raise RunHeldError(
                f"run {run_id} is already being worked on by herdr-orq pid {current}"
            )
        target = self._file(run_id)
        record = {"pid": os.getpid(), "start": self.start_time(os.getpid())}
        partial = target.with_suffix(".tmp")
        partial.write_text(json.dumps(record), encoding="utf-8")
        partial.replace(target)

    def release(self, run_id: RunId) -> None:
        """Drop this process's record; another process's record stays."""
        if self._record(run_id) == (os.getpid(), self.start_time(os.getpid())):
            self._file(run_id).unlink(missing_ok=True)

    def holder(self, run_id: RunId) -> int | None:
        record = self._record(run_id)
        if record is None:
            return None
        pid, start = record
        return pid if self._alive(pid) and self.start_time(pid) == start else None

    def interrupt(self, pid: int) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGINT)

    def wait_gone(self, pid: int, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while self._alive(pid):
            if time.monotonic() >= deadline:
                return False
            time.sleep(POLL_S)
        return True

    def start_time(self, pid: int) -> int | None:
        """The process start time in clock ticks, ``None`` when it is gone."""
        fields = self._stat(pid)
        return int(fields[_START_FIELD]) if fields is not None else None

    # -- internals ------------------------------------------------------------ #

    def _file(self, run_id: RunId) -> Path:
        return self._run_dir(run_id) / HOLDER_FILE

    def _record(self, run_id: RunId) -> tuple[int, int | None] | None:
        try:
            data = json.loads(self._file(run_id).read_text(encoding="utf-8"))
            pid, start = data["pid"], data["start"]
        except OSError, ValueError, KeyError, TypeError:
            return None
        if not isinstance(pid, int) or not (start is None or isinstance(start, int)):
            return None
        return pid, start

    def _alive(self, pid: int) -> bool:
        fields = self._stat(pid)
        return fields is not None and fields[_STATE_FIELD] != "Z"

    def _stat(self, pid: int) -> list[str] | None:
        """The fields of ``/proc/<pid>/stat`` after the command name, ``None`` if gone."""
        try:
            text = (self._proc / str(pid) / "stat").read_text(encoding="utf-8")
        except OSError:
            return None
        return text[text.rfind(")") + 2 :].split()

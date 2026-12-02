"""The subprocess seam adapters run external commands through (fakeable in tests)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence


@dataclass(frozen=True, slots=True)
class ProcessResult:
    returncode: int
    stdout: str
    stderr: str


class ProcessRunner(Protocol):
    def __call__(self, argv: Sequence[str]) -> ProcessResult:
        """Run ``argv`` to completion, capturing text output.

        Raises ``FileNotFoundError`` when the executable does not exist.
        """
        ...


class CommandRunner(Protocol):
    """A :class:`ProcessRunner` that can also pick the working directory and a timeout."""

    def __call__(
        self, argv: Sequence[str], *, cwd: str | None = None, timeout_s: float | None = None
    ) -> ProcessResult:
        """Run ``argv`` in ``cwd`` (default: inherited), capturing text output.

        Raises ``FileNotFoundError`` when the executable does not exist and
        ``subprocess.TimeoutExpired`` when ``timeout_s`` elapses first.
        """
        ...


def run_process(
    argv: Sequence[str], *, cwd: str | None = None, timeout_s: float | None = None
) -> ProcessResult:
    """Default runner: :func:`subprocess.run` without a shell, in ``cwd``, up to ``timeout_s``.

    stdin is closed: none of the wrapped CLIs needs it, and an agent CLI such as
    ``claude -p`` would otherwise wait on an inherited pipe.
    """
    proc = subprocess.run(  # noqa: S603
        list(argv),
        capture_output=True,
        text=True,
        check=False,
        cwd=cwd,
        timeout=timeout_s,
        stdin=subprocess.DEVNULL,
    )
    return ProcessResult(proc.returncode, proc.stdout, proc.stderr)


def captured_text(value: object) -> str:
    """Output captured on a :class:`subprocess.TimeoutExpired` (bytes, text or ``None``)."""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""

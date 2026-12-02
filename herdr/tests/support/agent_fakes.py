"""A fake :class:`~herdr_kit.adapters.process.CommandRunner` for the agent CLI adapters."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.adapters.process import ProcessResult

if TYPE_CHECKING:
    from collections.abc import Sequence

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "agent_runner"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@dataclass
class Call:
    argv: list[str]
    cwd: str | None
    timeout_s: float | None


@dataclass
class FakeCommandRunner:
    """Answers with the queued results in order, then ``result`` (or raises); records calls."""

    result: ProcessResult = field(default_factory=lambda: ProcessResult(0, "", ""))
    queued: list[ProcessResult] = field(default_factory=list)
    missing_binary: bool = False
    times_out: bool = False
    calls: list[Call] = field(default_factory=list)

    def __call__(
        self, argv: Sequence[str], *, cwd: str | None = None, timeout_s: float | None = None
    ) -> ProcessResult:
        self.calls.append(Call(list(argv), cwd, timeout_s))
        if self.missing_binary:
            raise FileNotFoundError(argv[0])
        if self.times_out:
            raise subprocess.TimeoutExpired(list(argv), timeout_s or 0)
        return self.queued.pop(0) if self.queued else self.result

    @property
    def argv(self) -> list[str]:
        return self.calls[-1].argv


def answering(stdout: str, rc: int = 0, stderr: str = "") -> FakeCommandRunner:
    return FakeCommandRunner(ProcessResult(rc, stdout, stderr))

"""E2eTestAnalyzer over Node: ``e2e_test_guard.cjs`` (shipped with herdr-kit) parses the
agent's test with the TypeScript compiler of the front worktree and reports the rules
it breaks (see the script for the rule list).

The script only parses, never runs the test. Its JSON answer is validated here
(:class:`GuardReport`); anything else fails closed with :class:`GuardError`: no
``node``, no ``typescript`` in the worktree, a timeout, a non-zero exit, output that is
too large, not JSON, of another guard or another version.
"""

from __future__ import annotations

import subprocess
from importlib.resources import as_file, files
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from herdr_kit.adapters.process import run_process
from herdr_kit.verification.application.ports import GuardError
from herdr_kit.verification.domain.guard import GuardFinding

if TYPE_CHECKING:
    from herdr_kit.adapters.process import CommandRunner

SCRIPT = "e2e_test_guard.cjs"
DEFAULT_TIMEOUT_S = 30.0
MAX_OUTPUT_CHARS = 1 << 20
TESTS_DIR = "tests"


class _Finding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule: str = Field(pattern=r"^[a-z][a-z-]{1,40}$")
    line: int = Field(ge=1)
    snippet: str = Field(max_length=400)


class GuardReport(BaseModel):
    """The script's answer, exactly (any other shape is rejected)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    guard: Literal["herdr-kit-e2e-test-guard"]
    version: Literal[1]
    typescript: str = Field(max_length=40)
    findings: list[_Finding] = Field(max_length=1000)


class NodeE2eTestAnalyzer:
    def __init__(
        self,
        runner: CommandRunner = run_process,
        *,
        node: str = "node",
        typescript_from: str | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        """``typescript_from``: the folder ``typescript`` is resolved from (default: the
        analyzed worktree, whose dependencies were installed before the agent ran)."""
        self._runner = runner
        self._node = node
        self._typescript_from = typescript_from
        self._timeout_s = timeout_s

    def analyze(self, worktree: str, test_file: str) -> tuple[GuardFinding, ...]:
        root = Path(worktree)
        resource = files("herdr_kit.adapters").joinpath(SCRIPT)
        with as_file(resource) as script:
            argv = [
                self._node,
                str(script),
                self._typescript_from or worktree,
                str(root / TESTS_DIR),
                str(root / test_file),
            ]
            try:
                result = self._runner(argv, timeout_s=self._timeout_s)
            except FileNotFoundError as exc:
                raise GuardError(f"node not found: {exc}") from exc
            except subprocess.TimeoutExpired as exc:
                raise GuardError(f"the test guard timed out after {self._timeout_s:g}s") from exc
        if result.returncode != 0:
            detail = (result.stderr or f"exit {result.returncode}").strip()[:500]
            raise GuardError(f"the test guard could not analyze {test_file}: {detail}")
        return parse_report(result.stdout, test_file)


def parse_report(output: str, test_file: str) -> tuple[GuardFinding, ...]:
    """The findings of a validated guard answer, against ``test_file``.

    Raises:
        GuardError: the answer is too large or not exactly a version-1 guard report.
    """
    if len(output) > MAX_OUTPUT_CHARS:
        raise GuardError("the test guard's answer is too large")
    try:
        report = GuardReport.model_validate_json(output)
    except ValidationError as exc:
        raise GuardError(
            f"the test guard's answer is malformed: {exc.error_count()} error(s)"
        ) from exc
    return tuple(GuardFinding(f.rule, test_file, f.line, f.snippet) for f in report.findings)

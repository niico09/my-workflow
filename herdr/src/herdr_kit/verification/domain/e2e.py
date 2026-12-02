"""The E2E step of a verification: which test file, and what its outcome was.

The verdict always comes from the E2E runner's exit code on a run herdr-orq starts
itself after the agent finished, never from what the agent says.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from herdr_kit.orchestration.domain.run import RunId
    from herdr_kit.verification.domain.guard import GuardOutcome

_ID_STAMP = len("YYYYMMDD-HHMMSS-")
TESTS_DIR = "tests"
OUTPUT_ROOT = ".e2e"
"""The agentic runner's output folder in the front repo (report, results, logs)."""


class E2eVerdict(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    """No frontend with an E2E runner: there is nothing to drive."""


@dataclass(frozen=True, slots=True)
class E2eOutcome:
    verdict: E2eVerdict
    detail: str
    exit_code: int | None = None
    test_file: str | None = None
    """The test, relative to the front repo (``tests/<slug>.e2e.ts``)."""
    command: str | None = None
    agent_note: str | None = None
    """What went wrong with the E2E agent, when something did (the run may still pass:
    the test file is what counts)."""
    repaired: bool = False
    """The verdict comes from the second run, after the agent's one repair round."""
    guards: tuple[GuardOutcome, ...] = ()
    """The guard check after each agent step, in order (draft, then repair)."""

    @property
    def guard_rejected(self) -> bool:
        """A guard check rejected the agent's changes: nothing was run."""
        return any(not g.passed for g in self.guards)


def run_slug(run_id: RunId) -> str:
    """The task slug of the run id: ``20261127-021509-add-favorites`` -> ``add-favorites``."""
    return str(run_id)[_ID_STAMP:]


def e2e_test_path(run_id: RunId) -> str:
    return f"{TESTS_DIR}/{run_slug(run_id)}.e2e.ts"


def output_dir(run_id: RunId) -> str:
    """Where the deterministic run writes its report and artifacts, in the front repo."""
    return f"{OUTPUT_ROOT}/herdr-{run_slug(run_id)}"

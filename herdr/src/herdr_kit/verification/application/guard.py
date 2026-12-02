"""``GuardE2eTest``: the host-side check after every E2E agent step (see
:mod:`herdr_kit.verification.domain.guard` for what it guards and why).

:meth:`GuardE2eTest.before` snapshots the worktree right before the agent runs;
:meth:`GuardE2eTest.check` compares right after it: scope first, then (when the test
file is sound) its content. Any finding, and any failure of the guard itself, rejects
the test and restores the worktree to the integration commit. It fails closed: there
is no path from an error to a pass.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.verification.application.ports import GuardError
from herdr_kit.verification.domain.guard import (
    MAX_TEST_BYTES,
    GuardFinding,
    GuardOutcome,
    analyzable,
    scope_findings,
)

if TYPE_CHECKING:
    from herdr_kit.verification.application.ports import E2eTestAnalyzer, WorktreeInspector
    from herdr_kit.verification.domain.guard import WorktreeSnapshot

GUARD_ERROR = "guard-error"
RESTORED = "worktree restored to the integration commit"


class GuardE2eTest:
    def __init__(
        self,
        inspector: WorktreeInspector,
        analyzer: E2eTestAnalyzer,
        *,
        max_bytes: int = MAX_TEST_BYTES,
    ) -> None:
        self._inspector = inspector
        self._analyzer = analyzer
        self._max_bytes = max_bytes

    def before(self, worktree: str, test_file: str) -> WorktreeSnapshot:
        """The worktree before an agent step. Raises :class:`GuardError` (the step must
        then not run)."""
        return self._inspector.snapshot(worktree, test_file)

    def check(
        self, worktree: str, test_file: str, before: WorktreeSnapshot, *, round_: str
    ) -> GuardOutcome:
        """Judge what the ``round_`` step left; a rejection restores the worktree."""
        try:
            after = self._inspector.snapshot(worktree, test_file)
            findings = scope_findings(before, after, test_file, max_bytes=self._max_bytes)
            if analyzable(after, max_bytes=self._max_bytes):
                findings += self._analyzer.analyze(worktree, test_file)
        except GuardError as exc:
            findings = (rejection(test_file, exc),)
        if not findings:
            return GuardOutcome(round_)
        return GuardOutcome(round_, findings, (self._restore(worktree, before),))

    def _restore(self, worktree: str, before: WorktreeSnapshot) -> str:
        try:
            self._inspector.restore(worktree, before)
        except GuardError as exc:
            return f"the worktree could not be restored: {exc}"
        return RESTORED


def rejection(test_file: str, error: GuardError) -> GuardFinding:
    """The finding of a guard that could not do its job (fail closed)."""
    return GuardFinding(GUARD_ERROR, test_file, snippet=str(error))

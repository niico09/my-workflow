"""``RunStack``: bring the parent's QA stack up against a run's integration worktrees.

``up`` adds a detached worktree of the QA harness at ``<run dir>/qa`` (the owner's
checkout is never touched), lets the :class:`QaStack` point that worktree's client
manifest at the integration worktrees, check the manifest's ports and run the harness.
Every failure becomes a ``FAILED`` :class:`StackOutcome` rather than an exception, so
the caller always reaches ``down``, which stops what was started, keeps the harness
logs as evidence and removes the harness worktree (unless asked to keep it).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from herdr_kit.verification.application.ports import (
    GitWorkspaceError,
    StackError,
    StackRequest,
)
from herdr_kit.verification.domain.stack import (
    SIDE_KEYS,
    StackConfigError,
    StackOutcome,
    StackStatus,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from herdr_kit.verification.application.ports import Evidence, GitWorkspace, QaStack
    from herdr_kit.verification.domain.integration import DevRepo, IntegrationOutcome
    from herdr_kit.verification.domain.stack import QaTarget

HARNESS_DIR = "qa"
LOG = "stack/client-up.log"
LOGS = "stack/logs"
NO_HARNESS = (
    "no QA harness in the parent manifest: no stack was started (the front's E2E runner "
    "must bring up whatever it needs)"
)


@dataclass
class StackSession:
    outcome: StackOutcome
    qa: QaTarget | None = None
    harness_dir: str | None = None
    """Set once the harness worktree exists (it has to be removed)."""
    request: StackRequest | None = None
    """Set once the stack was prepared (it has to be stopped)."""
    notes: list[str] = field(default_factory=list[str])


class RunStack:
    def __init__(self, git: GitWorkspace, stack: QaStack, *, timeout_s: float) -> None:
        self._git = git
        self._stack = stack
        self._timeout_s = timeout_s

    def up(  # noqa: PLR0913 (what one stack needs to know about its run)
        self,
        qa: QaTarget | None,
        *,
        repos: Sequence[DevRepo],
        integration: IntegrationOutcome,
        run_dir: str,
        project: str,
        evidence: Evidence,
    ) -> StackSession:
        if qa is None:
            return StackSession(StackOutcome(StackStatus.SKIPPED, NO_HARNESS))
        harness = str(PurePosixPath(run_dir) / HARNESS_DIR)
        session = StackSession(StackOutcome(StackStatus.FAILED, "not started"), qa)
        try:
            self._git.discard(qa.checkout, harness, None)
            self._git.add_worktree(qa.checkout, harness, "HEAD", None)
        except GitWorkspaceError as exc:
            session.outcome = StackOutcome(StackStatus.FAILED, f"QA harness worktree: {exc}")
            return session
        session.harness_dir = harness
        try:
            session.request = self._request(
                qa,
                repos=repos,
                integration=integration,
                harness=harness,
                project=project,
                evidence=evidence,
            )
            self._stack.prepare(session.request)
            self._stack.start(session.request)
        except (StackError, StackConfigError, OSError) as exc:
            session.outcome = StackOutcome(StackStatus.FAILED, str(exc), _log(session))
            return session
        session.outcome = StackOutcome(StackStatus.UP, f"{qa.client} stack up from {qa.key}", LOG)
        return session

    def down(self, session: StackSession, evidence: Evidence, *, keep: bool) -> list[str]:
        """Stop the stack, keep its logs, remove the harness worktree unless ``keep``.
        Returns the problems; never raises."""
        notes = list(session.notes)
        if session.request is not None:
            notes += self._stack.stop(session.request)
            try:
                evidence.copy_tree(self._stack.logs_dir(session.request), LOGS)
            except OSError as exc:
                notes.append(f"could not keep the stack logs: {exc}")
        if session.qa is not None and session.harness_dir is not None and not keep:
            try:
                self._git.discard(session.qa.checkout, session.harness_dir, None)
            except GitWorkspaceError as exc:
                notes.append(f"{session.qa.key}: cleanup failed: {exc}")
        return notes

    def _request(  # noqa: PLR0913 (assembles one request)
        self,
        qa: QaTarget,
        *,
        repos: Sequence[DevRepo],
        integration: IntegrationOutcome,
        harness: str,
        project: str,
        evidence: Evidence,
    ) -> StackRequest:
        locals_: dict[str, str] = {}
        for repo in repos:
            worktree = integration.worktree(repo.key)
            key = SIDE_KEYS.get(repo.side or "")
            if key and worktree:
                locals_[key] = worktree
        return StackRequest(
            harness_dir=harness,
            client=qa.client,
            up_script=qa.up_script,
            locals=locals_,
            project=project,
            log_file=evidence.path(LOG),
            timeout_s=self._timeout_s,
        )


def _log(session: StackSession) -> str | None:
    return LOG if session.request is not None else None

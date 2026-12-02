"""Ports the verification use cases depend on; adapters implement them."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import PurePath

    from herdr_kit.orchestration.domain.journal import JournalEntry
    from herdr_kit.orchestration.domain.run import RunId, RunState
    from herdr_kit.planning.domain.plan import Plan
    from herdr_kit.verification.domain.env import EnvFile
    from herdr_kit.verification.domain.guard import GuardFinding, WorktreeSnapshot


class GitWorkspaceError(Exception):
    """git refused a command, failed, or could not be run."""


@dataclass(frozen=True, slots=True)
class MergeResult:
    conflicts: tuple[str, ...] = ()
    """Files left conflicted; empty when the merge committed."""

    @property
    def merged(self) -> bool:
        return not self.conflicts


class GitWorkspace(Protocol):
    """Local git operations on a repo's checkout and its worktrees. Never pushes.

    Every method raises :class:`GitWorkspaceError` on failure.
    """

    def refresh(self, checkout: str) -> None:
        """Fetch the ``origin`` remote's branches, when the repo has one."""
        ...

    def start_point(self, checkout: str, base: str) -> str:
        """The ref integration starts from: ``origin/<base>`` when known, else ``<base>``."""
        ...

    def branch_ref(self, checkout: str, branch: str) -> str:
        """The ref of a task branch: the local branch, else ``origin/<branch>``."""
        ...

    def fetch_branch(self, checkout: str, branch: str) -> str:
        """Fetch ``branch`` from ``origin`` and return its remote-tracking ref
        (``origin/<branch>``). Never falls back to a local branch."""
        ...

    def contains(self, checkout: str, ref: str, commit: str) -> bool:
        """Whether ``commit`` is already part of ``ref``'s history (``False`` when the
        checkout does not have ``commit`` at all)."""
        ...

    def add_worktree(self, checkout: str, path: str, start: str, branch: str | None) -> None:
        """Add a worktree at ``path`` on a new local ``branch`` from ``start``, or
        detached at ``start`` when ``branch`` is ``None``."""
        ...

    def merge(self, worktree: str, ref: str) -> MergeResult:
        """``merge --no-ff --no-edit``; a conflicted merge is left in progress."""
        ...

    def abort_merge(self, worktree: str) -> None: ...

    def head(self, worktree: str) -> str:
        """The commit checked out in ``worktree``."""
        ...

    def discard(self, checkout: str, path: str, branch: str | None) -> None:
        """Remove the worktree at ``path`` (even with changes) and delete the local
        ``branch``; whatever does not exist is skipped."""
        ...


# --------------------------------------------------------------------------- #
# Evidence: what a verification keeps under runs/<id>/evidence/
# --------------------------------------------------------------------------- #


class Evidence(Protocol):
    """One run's evidence folder. Names are POSIX paths relative to it; sources are
    copied (never moved). Raises ``OSError`` when the folder cannot be written."""

    def path(self, name: str) -> str:
        """Absolute path of ``name`` (its parent folders exist), for a tool that writes
        its own output there."""
        ...

    def clear(self) -> None:
        """Drop everything a previous verification of the run kept, so the report lists
        only this one's files."""
        ...

    def write_text(self, name: str, text: str) -> str: ...

    def copy_file(self, source: str, name: str) -> str | None:
        """Copy one file; ``None`` (nothing copied) when ``source`` does not exist."""
        ...

    def copy_tree(self, source: str, name: str) -> str | None:
        """Copy a folder (replacing a previous copy); ``None`` when it does not exist."""
        ...

    def files(self) -> tuple[str, ...]:
        """Every file kept so far, sorted."""
        ...

    def read_text(self, name: str) -> str | None:
        """A kept text file (undecodable bytes replaced); ``None`` when it is missing."""
        ...

    def rewrite_texts(self, transform: Callable[[str], str]) -> None:
        """Rewrite every text file kept so far through ``transform`` (redaction).

        Binaries (images, video, archives, anything with a NUL byte) and symlinks are
        left untouched; undecodable bytes of a text file survive unchanged.
        """
        ...


# --------------------------------------------------------------------------- #
# Env files: the allowlisted secrets the stack needs, present only while it runs
# --------------------------------------------------------------------------- #


class EnvFilesError(Exception):
    """An env file could not be installed. The message names paths, never contents."""


@dataclass(frozen=True, slots=True)
class InstalledEnv:
    """The env files one install put in place (what :meth:`EnvFiles.remove` takes away)."""

    files: tuple[EnvFile, ...]

    @property
    def paths(self) -> tuple[str, ...]:
        """The allowlisted names (relative to the parent), for reports."""
        return tuple(f.path for f in self.files)


class EnvFiles(Protocol):
    """Copies allowlisted env files into integration worktrees and takes them away again.

    Contents never reach a log, an exception or the evidence: only :meth:`secret_values`
    hands them out, for redaction.
    """

    def install(self, files: Sequence[EnvFile]) -> InstalledEnv:
        """Copy each file (mode ``0600``, symlinks never followed, an existing target
        never overwritten). All or nothing: on failure, what was copied is removed.
        Raises :class:`EnvFilesError`."""
        ...

    def remove(self, installed: InstalledEnv) -> list[str]:
        """Delete the installed copies; what is already gone is fine (idempotent).
        Returns the problems, never raises."""
        ...

    def secret_values(self, installed: InstalledEnv) -> frozenset[str]:
        """Every value the installed files hold (see :func:`~herdr_kit.verification.domain.
        secrets.env_values`). Raises :class:`EnvFilesError`."""
        ...


# --------------------------------------------------------------------------- #
# The QA stack
# --------------------------------------------------------------------------- #


class StackError(Exception):
    """The QA stack could not be prepared, brought up or read."""


class PortsBusyError(StackError):
    """A port the stack needs is already taken (another stack is running)."""

    def __init__(self, ports: tuple[int, ...]) -> None:
        listed = ", ".join(str(p) for p in ports)
        super().__init__(
            f"port(s) {listed} already in use, probably by a running dev stack: stop it and "
            "verify again (the harness would otherwise reuse it, testing other code)"
        )
        self.ports = ports


@dataclass(frozen=True, slots=True)
class StackRequest:
    harness_dir: str
    """The QA harness worktree the stack runs from."""
    client: str
    up_script: str
    locals: Mapping[str, str]
    """``be``/``fe`` -> integration worktree, written into the manifest copy."""
    project: str
    """Container project name, so the run's containers never mix with a dev stack's."""
    log_file: str
    """Where the harness output goes (inside the evidence folder)."""
    timeout_s: float


class QaStack(Protocol):
    """Brings a client's stack up from a QA harness worktree, and always down."""

    def prepare(self, request: StackRequest) -> None:
        """Point the harness worktree's manifest at the integration worktrees and check
        its ports. Raises :class:`PortsBusyError` and :class:`StackError`."""
        ...

    def start(self, request: StackRequest) -> None:
        """Run the harness until the stack is ready. Raises :class:`StackError`."""
        ...

    def stop(self, request: StackRequest) -> list[str]:
        """Stop whatever the harness started; returns the problems (never raises)."""
        ...

    def logs_dir(self, request: StackRequest) -> str:
        """Where the harness keeps its own logs (pid files, service logs)."""
        ...


# --------------------------------------------------------------------------- #
# The guard over the agent's test (see herdr_kit.verification.domain.guard)
# --------------------------------------------------------------------------- #


class GuardError(Exception):
    """The guard could not inspect, analyze or restore; the test counts as rejected."""


class WorktreeInspector(Protocol):
    """Reads and undoes what an agent step changed in a run's integration worktree.

    Both methods refuse (:class:`GuardError`) a folder that is not an integration
    worktree of a run.
    """

    def snapshot(self, worktree: str, test_file: str) -> WorktreeSnapshot:
        """The commit, every non-clean path (ignored ones only under ``tests/``) and the
        facts of ``test_file``. Raises :class:`GuardError`."""
        ...

    def restore(self, worktree: str, snapshot: WorktreeSnapshot) -> None:
        """Reset the worktree to ``snapshot.head``: tracked files restored, untracked
        files removed, ignored files under ``tests/`` removed (installed dependencies
        stay). Raises :class:`GuardError`."""
        ...


class E2eTestAnalyzer(Protocol):
    """Static analysis of one E2E test file (allowlist rules, no execution)."""

    def analyze(self, worktree: str, test_file: str) -> tuple[GuardFinding, ...]:
        """Every rule the file breaks. Raises :class:`GuardError` when it cannot tell
        (no analyzer, unreadable file, malformed output)."""
        ...


# --------------------------------------------------------------------------- #
# Running the integrated code
# --------------------------------------------------------------------------- #


class DependencyError(Exception):
    """A worktree's dependencies could not be installed."""


class DependencyInstaller(Protocol):
    def install(self, worktree: str, log_file: str) -> None:
        """Install the worktree's locked dependencies (a fresh worktree has none),
        writing the tool output to ``log_file``. Raises :class:`DependencyError`."""
        ...


class E2eRunError(Exception):
    """The E2E runner could not be run, or did not finish in time."""


class E2eExecutor(Protocol):
    def run(
        self, worktree: str, test_file: str, output_dir: str, *, timeout_s: float, log_file: str
    ) -> int:
        """Run one E2E test file in ``worktree`` (paths relative to it), artifacts into
        ``output_dir``, output to ``log_file``; return the runner's exit code.
        Raises :class:`E2eRunError`."""
        ...

    def command(self, worktree: str, test_file: str, output_dir: str) -> str:
        """The command line :meth:`run` uses in ``worktree``, for the report and the
        agent. Raises :class:`E2eRunError` when the worktree cannot run the E2E."""
        ...


# --------------------------------------------------------------------------- #
# The run, and the outside world
# --------------------------------------------------------------------------- #


class RunRecords(Protocol):
    """The part of a run store verification uses (the orchestration store fits)."""

    def load_plan(self, run_id: RunId) -> Plan | None: ...

    def save(self, state: RunState) -> None: ...

    def append_event(self, run_id: RunId, entry: JournalEntry) -> None: ...

    def run_dir(self, run_id: RunId) -> PurePath: ...

    def write_report(self, run_id: RunId, text: str) -> str:
        """Write the run's ``report.md`` (atomically); return its path."""
        ...


class GitHostError(Exception):
    """The Git host (GitHub) refused or could not be reached."""


class PrState(StrEnum):
    OPEN = "OPEN"
    MERGED = "MERGED"
    CLOSED = "CLOSED"


@dataclass(frozen=True, slots=True)
class PrHead:
    """Where a pull request comes from and goes to."""

    head_ref: str
    """The PR's head branch (for a stacked delivery, the top of the chain)."""
    base_ref: str
    state: PrState
    head_oid: str
    """The commit the head branch pointed at (for a merged PR, what was merged)."""


class GitHost(Protocol):
    def pr_head(self, pr_url: str) -> PrHead:
        """Read the pull request's head and base branches, its state and its head commit
        (read-only).
        Raises :class:`GitHostError`."""
        ...

    def comment(self, pr_url: str, body: str) -> None:
        """Post ``body`` as a comment on the pull request. Raises :class:`GitHostError`."""
        ...

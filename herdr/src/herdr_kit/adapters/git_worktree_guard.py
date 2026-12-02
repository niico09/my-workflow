"""WorktreeInspector over git: what the E2E agent changed in the front's integration
worktree, and how to undo it.

Before any git command the folder must be an integration worktree of a run
(``<parent>/.herdr/runs/<id>/integ/<repo>``, no symlink on the way) whose ``.git`` file
names a git dir outside the worktree that links back to it (git's own ``gitdir``
back-reference): an agent cannot point git at a repository or configuration of its
own, and the destructive commands of :meth:`GitWorktreeInspector.restore` (``reset
--hard``, ``clean``) never run anywhere else. Hooks and fsmonitor are disabled on every
command. Nothing here commits or pushes.
"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from herdr_kit.adapters.process import run_process
from herdr_kit.verification.application.ports import GuardError
from herdr_kit.verification.domain.guard import ChangeKind, FileFacts, PathEntry, WorktreeSnapshot

if TYPE_CHECKING:
    from herdr_kit.adapters.process import CommandRunner, ProcessResult

DEFAULT_TIMEOUT_S = 60.0
TESTS_DIR = "tests"
SAFE_CONFIG = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")
STATUS = ("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
_EXEC_BITS = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH


class GitWorktreeInspector:
    def __init__(
        self, runner: CommandRunner = run_process, *, timeout_s: float = DEFAULT_TIMEOUT_S
    ) -> None:
        self._runner = runner
        self._timeout_s = timeout_s

    def snapshot(self, worktree: str, test_file: str) -> WorktreeSnapshot:
        check_integration_worktree(worktree)
        head = self._git(worktree, "rev-parse", "--verify", "HEAD").stdout.strip()
        listed = _parse_status(self._git(worktree, *STATUS).stdout)
        ignored = _parse_status(
            self._git(worktree, *STATUS, "--ignored=traditional", "--", TESTS_DIR).stdout
        )
        listed += [(path, kind) for path, kind in ignored if kind is ChangeKind.IGNORED]
        root = Path(worktree)
        entries = tuple(
            PathEntry(path, kind, _digest(root / path))
            for path, kind in sorted(dict(listed).items())
        )
        return WorktreeSnapshot(head, entries, _facts(root / test_file))

    def restore(self, worktree: str, snapshot: WorktreeSnapshot) -> None:
        check_integration_worktree(worktree)
        self._git(worktree, "reset", "--hard", "--quiet", snapshot.head)
        self._git(worktree, "clean", "-ffdq")
        self._git(worktree, "clean", "-ffdxq", "--", TESTS_DIR)

    def _git(self, worktree: str, *args: str) -> ProcessResult:
        argv = ["git", "-C", worktree, *SAFE_CONFIG, *args]
        try:
            result = self._runner(argv, timeout_s=self._timeout_s)
        except FileNotFoundError as exc:
            raise GuardError(f"git not found: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise GuardError(f"git {args[0]} timed out after {self._timeout_s:g}s") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or f"exit {result.returncode}").strip()
            raise GuardError(f"git {' '.join(args)} in {worktree}: {detail}")
        return result


def check_integration_worktree(worktree: str) -> None:
    """Refuse anything but a real integration worktree of a run.

    Raises:
        GuardError: the path is relative, a link, not shaped
            ``<parent>/.herdr/runs/<id>/integ/<repo>``, or its ``.git`` file does not
            belong to it.
    """
    path = PurePosixPath(worktree)
    real = os.path.realpath(worktree)
    shaped = (
        len(path.parents) >= 5  # noqa: PLR2004 (<parent>/.herdr/runs/<id>/integ/<repo>)
        and path.parents[0].name == "integ"
        and path.parents[2].name == "runs"
        and path.parents[3].name == ".herdr"
    )
    if not (path.is_absolute() and real == os.path.normpath(worktree) and shaped):
        raise GuardError(f"{worktree} is not an integration worktree of a run; refusing")
    if not Path(worktree).is_dir():
        raise GuardError(f"the integration worktree {worktree} does not exist")
    _check_git_link(Path(worktree))


def _check_git_link(worktree: Path) -> None:
    dot_git = worktree / ".git"
    try:
        if not stat.S_ISREG(dot_git.lstat().st_mode):
            raise GuardError(f"{dot_git} is not a worktree's .git file")
        text = dot_git.read_text(encoding="utf-8").strip()
        if not text.startswith("gitdir: "):
            raise GuardError(f"{dot_git} names no git dir")
        gitdir = Path(text.removeprefix("gitdir: "))
        back = (gitdir / "gitdir").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise GuardError(f"{dot_git} cannot be checked: {exc}") from exc
    inside = Path(os.path.realpath(gitdir)).is_relative_to(os.path.realpath(worktree))
    if not gitdir.is_absolute() or inside:
        raise GuardError(f"{dot_git} points inside the worktree or nowhere")
    if os.path.realpath(back) != os.path.realpath(dot_git):
        raise GuardError(f"{dot_git} points to a git dir that does not belong to it")


def _parse_status(output: str) -> list[tuple[str, ChangeKind]]:
    """``--porcelain=v1 -z --no-renames``: ``XY path`` records separated by NUL."""
    found: list[tuple[str, ChangeKind]] = []
    for record in output.split("\0"):
        if len(record) < 4:  # noqa: PLR2004 ("XY p" at least)
            continue
        found.append((record[3:].rstrip("/"), _kind(record[:2])))
    return found


def _kind(code: str) -> ChangeKind:
    if code == "??":
        return ChangeKind.UNTRACKED
    if code == "!!":
        return ChangeKind.IGNORED
    if "U" in code or code in {"AA", "DD"}:
        return ChangeKind.UNMERGED
    for letter, kind in (
        ("D", ChangeKind.DELETED),
        ("R", ChangeKind.RENAMED),
        ("C", ChangeKind.COPIED),
        ("T", ChangeKind.TYPE_CHANGED),
        ("A", ChangeKind.ADDED),
    ):
        if letter in code:
            return kind
    return ChangeKind.MODIFIED


def _digest(path: Path) -> str:
    """sha256 of a file (of its target for a link, ``dir`` for a folder); ``""`` if gone."""
    try:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            return hashlib.sha256(b"link:" + os.fsencode(path.readlink())).hexdigest()
        if stat.S_ISDIR(mode):
            return "dir"
        digest = hashlib.sha256(f"mode:{stat.S_IMODE(mode):o}:".encode())
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 16), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise GuardError(f"cannot fingerprint {path}: {exc}") from exc


def _facts(path: Path) -> FileFacts | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise GuardError(f"cannot inspect {path}: {exc}") from exc
    return FileFacts(
        symlink=stat.S_ISLNK(info.st_mode),
        regular=stat.S_ISREG(info.st_mode),
        size=info.st_size,
        executable=bool(info.st_mode & _EXEC_BITS),
    )

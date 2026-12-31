"""Run a check on the base of a flow, in place, without touching the developer's checkout.

A clean worktree would not do: it has no ``node_modules`` or ``.venv``, and linking them
makes workspaces and editable installs resolve to the candidate's code. Instead bubblewrap
mounts an overlay on the checkout's own path: ignored files stay, the changed files are
reverted to the base inside it, and every write lands in a scratch folder.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Self

from herdr_kit.adapters.process import run_process
from herdr_kit.flow.domain.errors import FlowError

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

    from herdr_kit.flow.domain.checks_gate import CheckRunResult, PreReviewCheck

_SCRATCH_PREFIX = "baseline-"
_SUBMODULE_MODE = "160000"
_REVERT_THEN_RUN = """
export GIT_INDEX_FILE="$1"
git read-tree HEAD && git add -A && git read-tree --reset -u "$2" || exit 125
unset GIT_INDEX_FILE
cd "$3" || exit 125
shift 3
exec "$@"
"""


def merge_base(cwd: str, base: str) -> str | None:
    """The commit the checkout's branch left ``base`` at, ``None`` when it cannot be told."""
    for ref in (f"origin/{base}", base):
        found = _git(cwd, "merge-base", "HEAD", ref)
        if found:
            return found
    return None


def _git(cwd: str, *args: str) -> str:
    done = run_process(["git", "-C", cwd, *args])
    return done.stdout.strip() if done.returncode == 0 else ""


def changed_paths(cwd: str, commit: str) -> tuple[str, ...]:
    """What the checkout changes since ``commit``; a changed submodule counts as ``.gitmodules``."""
    paths = [
        name for name in _git(cwd, "ls-files", "-oz", "--exclude-standard").split("\0") if name
    ]
    fields = _git(cwd, "diff", "--raw", "--no-renames", "-z", commit).split("\0")
    for meta, name in zip(fields[::2], fields[1::2], strict=False):
        paths.append(".gitmodules" if _SUBMODULE_MODE in meta else name)
    return tuple(paths)


def sweep_scratch(parent: Path) -> None:
    """Remove what base runs killed before their cleanup left under ``parent``.

    Best effort: what cannot be removed stays, it only takes disk space.
    """
    for left in parent.glob(f"{_SCRATCH_PREFIX}*"):
        # The kernel's work folder has no permissions and a check may leave read-only ones.
        for folder, names, _files in left.walk():
            for name in names:
                if not (folder / name).is_symlink():
                    (folder / name).chmod(0o700)
        shutil.rmtree(left, ignore_errors=True)


def _overlay(folder: str, scratch: Path) -> list[str]:
    """bwrap arguments that send every write under ``folder`` to ``scratch``."""
    upper, work = scratch / "upper", scratch / "work"
    for path in (upper, work):
        path.mkdir(parents=True, exist_ok=True)
    return ["--overlay-src", folder, "--overlay", str(upper), str(work), folder]


class NotACheckoutError(FlowError):
    """The folder a check runs in is not inside a git checkout."""


class OverlayBaseline:
    """The checkout at ``commit``; checks run on it one after another and share their writes.

    When bubblewrap is missing or cannot mount the overlay the check just fails with that
    message, which never matches the candidate's failure.
    """

    def __init__(
        self,
        cwd: str,
        commit: str,
        scratch_parent: Path,
        run: Callable[[PreReviewCheck, str], CheckRunResult],
    ) -> None:
        self._cwd = cwd
        self._commit = commit
        self._run = run
        # On disk next to the flow state: a build may write more than a tmpfs should hold.
        self._scratch = tempfile.TemporaryDirectory(prefix=_SCRATCH_PREFIX, dir=scratch_parent)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._scratch.cleanup()

    def run(self, check: PreReviewCheck) -> CheckRunResult:
        """Run ``check`` on the base.

        Raises:
            NotACheckoutError: the working directory is not inside a git checkout.
        """
        # The overlay must cover the whole checkout: git reverts files anywhere in it.
        root = _git(self._cwd, "rev-parse", "--show-toplevel")
        if not root:
            raise NotACheckoutError(self._cwd)
        scratch = Path(self._scratch.name)
        argv = ["bwrap", "--dev-bind", "/", "/"]
        # A linked worktree keeps its index and refs in the main checkout's git folder.
        git_dir = _git(self._cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if not Path(git_dir).is_relative_to(root):
            argv += _overlay(git_dir, scratch / "git")
        argv += _overlay(root, scratch / "tree")
        argv += ["--unshare-pid", "--proc", "/proc", "--die-with-parent", "--chdir", root, "--"]
        argv += ["sh", "-c", _REVERT_THEN_RUN, "sh", str(scratch / "index")]
        argv += [self._commit, self._cwd, *check.cmd]
        return self._run(replace(check, cmd=tuple(argv)), self._cwd)

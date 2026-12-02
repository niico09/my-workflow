"""GitWorkspace over the ``git`` command line (``git -C <dir> ...``, no shell).

Merges run with a fixed local identity (``herdr-orq``) and ``--no-verify``: the
integration branch is a throwaway local branch, never pushed, so repo hooks (husky,
commit-msg linters) have nothing to guard there. Nothing here pushes.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.adapters.process import run_process
from herdr_kit.verification.application.ports import GitWorkspaceError, MergeResult

if TYPE_CHECKING:
    from herdr_kit.adapters.process import CommandRunner, ProcessResult

DEFAULT_TIMEOUT_S = 120.0
FETCH_TIMEOUT_S = 120.0
IDENTITY = ("-c", "user.name=herdr-orq", "-c", "user.email=herdr-orq@localhost.invalid")


class GitCliWorkspace:
    def __init__(
        self, runner: CommandRunner = run_process, *, timeout_s: float = DEFAULT_TIMEOUT_S
    ) -> None:
        self._runner = runner
        self._timeout_s = timeout_s

    def refresh(self, checkout: str) -> None:
        if self._git(checkout, "remote", "get-url", "origin", check=False).returncode != 0:
            return
        self._git(checkout, "fetch", "--quiet", "origin", timeout_s=FETCH_TIMEOUT_S)

    def start_point(self, checkout: str, base: str) -> str:
        if self._exists(checkout, f"refs/remotes/origin/{base}"):
            return f"origin/{base}"
        if self._exists(checkout, f"refs/heads/{base}"):
            return base
        raise GitWorkspaceError(f"{checkout}: no base branch {base!r} (local or origin)")

    def branch_ref(self, checkout: str, branch: str) -> str:
        if self._exists(checkout, f"refs/heads/{branch}"):
            return branch
        if self._exists(checkout, f"refs/remotes/origin/{branch}"):
            return f"origin/{branch}"
        raise GitWorkspaceError(f"{checkout}: no branch {branch!r} (local or origin)")

    def fetch_branch(self, checkout: str, branch: str) -> str:
        if (
            branch.startswith("-")
            or self._git(checkout, "check-ref-format", "--branch", branch, check=False).returncode
            != 0
        ):
            raise GitWorkspaceError(f"not a branch name: {branch!r}")
        if self._git(checkout, "remote", "get-url", "origin", check=False).returncode != 0:
            raise GitWorkspaceError(f"{checkout}: no origin remote to fetch {branch!r} from")
        refspec = f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
        self._git(checkout, "fetch", "--quiet", "origin", refspec, timeout_s=FETCH_TIMEOUT_S)
        return f"origin/{branch}"

    def contains(self, checkout: str, ref: str, commit: str) -> bool:
        if commit.startswith("-") or not self._exists(checkout, f"{commit}^{{commit}}"):
            return False
        result = self._git(checkout, "merge-base", "--is-ancestor", commit, ref, check=False)
        if result.returncode not in (0, 1):
            raise GitWorkspaceError(
                f"git merge-base {commit} {ref} in {checkout}: {_detail(result)}"
            )
        return result.returncode == 0

    def add_worktree(self, checkout: str, path: str, start: str, branch: str | None) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        where = ["-b", branch] if branch else ["--detach"]
        self._git(checkout, "worktree", "add", "--quiet", *where, path, start)

    def merge(self, worktree: str, ref: str) -> MergeResult:
        result = self._git(
            worktree, *IDENTITY, "merge", "--no-ff", "--no-edit", "--no-verify", ref, check=False
        )
        if result.returncode == 0:
            return MergeResult()
        unmerged = self._git(worktree, "diff", "--name-only", "--diff-filter=U", check=False)
        files = tuple(line for line in unmerged.stdout.splitlines() if line.strip())
        if not files:
            raise GitWorkspaceError(f"merge {ref} in {worktree} failed: {_detail(result)}")
        return MergeResult(files)

    def abort_merge(self, worktree: str) -> None:
        self._git(worktree, "merge", "--abort")

    def head(self, worktree: str) -> str:
        return self._git(worktree, "rev-parse", "HEAD").stdout.strip()

    def discard(self, checkout: str, path: str, branch: str | None) -> None:
        if Path(path).exists():
            self._git(checkout, "worktree", "remove", "--force", "--force", path)
        self._git(checkout, "worktree", "prune")
        if branch and self._exists(checkout, f"refs/heads/{branch}"):
            self._git(checkout, "branch", "-D", branch)

    def _exists(self, checkout: str, ref: str) -> bool:
        result = self._git(checkout, "rev-parse", "--verify", "--quiet", ref, check=False)
        return result.returncode == 0

    def _git(
        self, cwd: str, *args: str, check: bool = True, timeout_s: float | None = None
    ) -> ProcessResult:
        argv = ["git", "-C", cwd, *args]
        timeout = timeout_s or self._timeout_s
        try:
            result = self._runner(argv, timeout_s=timeout)
        except FileNotFoundError as exc:
            raise GitWorkspaceError(f"git not found: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise GitWorkspaceError(
                f"git {' '.join(args[:2])} timed out after {timeout:g}s"
            ) from exc
        if check and result.returncode != 0:
            raise GitWorkspaceError(f"git {' '.join(args)} in {cwd}: {_detail(result)}")
        return result


def _detail(result: ProcessResult) -> str:
    return (result.stderr or result.stdout or f"exit {result.returncode}").strip()

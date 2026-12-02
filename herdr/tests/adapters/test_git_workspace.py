"""GitCliWorkspace on real throwaway repositories (global and system git config off)."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from support.agent_fakes import FakeCommandRunner
from support.git_repos import branch_with, commit, git, init_repo, isolated_git

from herdr_kit.adapters.git_workspace import GitCliWorkspace
from herdr_kit.verification.application.ports import GitWorkspaceError

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["isolated_git"]
pytestmark = pytest.mark.usefixtures("isolated_git")


def test_a_stacked_branch_merges_after_its_parent_on_a_local_integration_branch(
    tmp_path: Path,
) -> None:
    repo = init_repo(tmp_path / "be", {"app.txt": "base\n"})
    branch_with(repo, "api", "main", {"api.txt": "api\n"})
    branch_with(repo, "cache", "api", {"cache.txt": "cache\n"})
    worktree = str(tmp_path / "run" / "integ" / "be")
    ws = GitCliWorkspace()

    ws.add_worktree(str(repo), worktree, ws.start_point(str(repo), "main"), "integ/r1")
    for branch in ("api", "cache"):
        assert ws.merge(worktree, ws.branch_ref(str(repo), branch)).merged

    assert (tmp_path / "run" / "integ" / "be" / "cache.txt").read_text() == "cache\n"
    assert git(repo, "rev-parse", "integ/r1") == ws.head(worktree)
    assert git(repo, "rev-list", "--merges", "--count", "integ/r1") == "2"
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"  # checkout untouched


def test_a_conflict_reports_its_files_and_aborts_cleanly(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "be", {"app.txt": "base\n"})
    branch_with(repo, "left", "main", {"app.txt": "left\n"})
    branch_with(repo, "right", "main", {"app.txt": "right\n"})
    worktree = str(tmp_path / "integ")
    ws = GitCliWorkspace()
    ws.add_worktree(str(repo), worktree, "main", "integ/r1")
    assert ws.merge(worktree, "left").merged

    result = ws.merge(worktree, "right")
    ws.abort_merge(worktree)

    assert result.conflicts == ("app.txt",)
    assert git(tmp_path / "integ", "status", "--porcelain") == ""
    assert (tmp_path / "integ" / "app.txt").read_text() == "left\n"


def test_start_point_and_branches_come_from_origin_after_a_refresh(tmp_path: Path) -> None:
    upstream = init_repo(tmp_path / "upstream", {"app.txt": "v1\n"})
    checkout = tmp_path / "checkout"
    git(tmp_path, "clone", "-q", str(upstream), str(checkout))
    commit(upstream, {"app.txt": "v2\n"}, "newer base")
    branch_with(upstream, "pushed-only", "main", {"pr.txt": "pr\n"})
    ws = GitCliWorkspace()

    ws.refresh(str(checkout))

    assert ws.start_point(str(checkout), "main") == "origin/main"
    assert ws.branch_ref(str(checkout), "pushed-only") == "origin/pushed-only"


def test_a_repo_without_origin_uses_local_refs(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "be")
    ws = GitCliWorkspace()

    ws.refresh(str(repo))  # nothing to fetch

    assert ws.start_point(str(repo), "main") == "main"
    with pytest.raises(GitWorkspaceError, match="no branch 'ghost'"):
        ws.branch_ref(str(repo), "ghost")
    with pytest.raises(GitWorkspaceError, match="no base branch 'trunk'"):
        ws.start_point(str(repo), "trunk")


def test_discard_removes_a_dirty_worktree_and_its_branch_and_is_idempotent(
    tmp_path: Path,
) -> None:
    repo = init_repo(tmp_path / "be")
    worktree = tmp_path / "integ"
    ws = GitCliWorkspace()
    ws.add_worktree(str(repo), str(worktree), "main", "integ/r1")
    (worktree / "node_modules").mkdir()
    (worktree / "README.md").write_text("changed\n", encoding="utf-8")

    ws.discard(str(repo), str(worktree), "integ/r1")
    ws.discard(str(repo), str(worktree), "integ/r1")

    assert not worktree.exists()
    assert git(repo, "branch", "--list", "integ/*") == ""
    assert "integ" not in git(repo, "worktree", "list")


def test_an_untouched_repo_gets_a_detached_worktree(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "fe")
    worktree = tmp_path / "integ"
    ws = GitCliWorkspace()

    ws.add_worktree(str(repo), str(worktree), "main", None)

    assert git(worktree, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
    assert git(repo, "branch", "--list", "integ/*") == ""


def test_merges_are_committed_without_hooks_and_with_a_fixed_identity() -> None:
    fake = FakeCommandRunner()

    GitCliWorkspace(fake).merge("/wt", "api")

    assert fake.calls[0].argv == [
        "git", "-C", "/wt", "-c", "user.name=herdr-orq",
        "-c", "user.email=herdr-orq@localhost.invalid",
        "merge", "--no-ff", "--no-edit", "--no-verify", "api",
    ]  # fmt: skip


@pytest.mark.parametrize(
    "failure", [FileNotFoundError("git"), subprocess.TimeoutExpired(["git"], 1.0)]
)
def test_git_missing_or_hanging_is_a_workspace_error(failure: Exception) -> None:
    class Failing(FakeCommandRunner):
        def __call__(self, *args: object, **kwargs: object) -> object:  # type: ignore[override]
            raise failure

    with pytest.raises(GitWorkspaceError):
        GitCliWorkspace(Failing()).head("/wt")


def test_fetch_branch_brings_a_remote_only_branch_and_contains_checks_ancestry(
    tmp_path: Path,
) -> None:
    upstream = init_repo(tmp_path / "upstream", {"app.txt": "v1\n"})
    checkout = tmp_path / "checkout"
    git(tmp_path, "clone", "-q", str(upstream), str(checkout))
    branch_with(upstream, "top", "main", {"top.txt": "top\n"})
    ws = GitCliWorkspace()

    ref = ws.fetch_branch(str(checkout), "top")

    assert ref == "origin/top"
    assert git(checkout, "rev-parse", ref) == git(upstream, "rev-parse", "top")
    assert ws.contains(str(checkout), ref, "origin/main")
    assert not ws.contains(str(checkout), "origin/main", ref)


def test_contains_is_false_for_a_commit_the_checkout_does_not_have(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "be")

    assert not GitCliWorkspace().contains(str(repo), "main", "ab" * 20)


@pytest.mark.parametrize("branch", ["missing", "-x", "a..b"])
def test_fetch_branch_never_falls_back_to_local_refs(tmp_path: Path, branch: str) -> None:
    upstream = init_repo(tmp_path / "upstream")
    checkout = tmp_path / "checkout"
    git(tmp_path, "clone", "-q", str(upstream), str(checkout))

    with pytest.raises(GitWorkspaceError):
        GitCliWorkspace().fetch_branch(str(checkout), branch)


def test_fetch_branch_without_origin_fails(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "be")
    branch_with(repo, "local-only", "main", {"x.txt": "x\n"})

    with pytest.raises(GitWorkspaceError, match="no origin remote"):
        GitCliWorkspace().fetch_branch(str(repo), "local-only")

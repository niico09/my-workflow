"""GitWorktreeInspector on real git: what an agent changed in an integration worktree,
how it is undone, and where destructive commands refuse to run."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from support.git_repos import commit, git, init_repo, isolated_git

from herdr_kit.adapters.git_worktree_guard import GitWorktreeInspector
from herdr_kit.verification.application.ports import GuardError
from herdr_kit.verification.domain.guard import ChangeKind, WorktreeSnapshot, scope_findings

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["isolated_git"]
pytestmark = pytest.mark.usefixtures("isolated_git")

TEST = "tests/agregar-favoritos.e2e.ts"
FILES = {
    "package.json": '{"scripts": {"test:e2e": "e2e"}}\n',
    "e2e.config.ts": "export default {};\n",
    "tests/smoke.e2e.ts": "import { test } from '@e2e-dev/web';\n",
    "tests/helpers/login.ts": "export const login = 1;\n",
    ".gitignore": "node_modules/\n.env*\ntests/.auth/\n",
}


def front(tmp_path: Path) -> Path:
    """A front repo and its integration worktree, laid out like a run's."""
    repo = init_repo(tmp_path / "Acme-fe", FILES)
    worktree = tmp_path / "Acme" / ".herdr" / "runs" / "20261127-021509-x" / "integ" / "acme-fe"
    worktree.parent.mkdir(parents=True)
    git(repo, "worktree", "add", "-q", "-b", "integ/x", str(worktree), "main")
    (worktree / "node_modules" / "e2e").mkdir(parents=True)
    (worktree / "node_modules" / "e2e" / "index.js").write_text("ok\n", encoding="utf-8")
    return worktree


def write(root: Path, name: str, text: str = "x\n") -> Path:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def test_a_clean_worktree_then_only_the_test_file_passes_the_scope(tmp_path: Path) -> None:
    worktree, inspector = front(tmp_path), GitWorktreeInspector()

    before = inspector.snapshot(str(worktree), TEST)
    write(worktree, TEST, "import { test } from '@e2e-dev/web';\n")
    after = inspector.snapshot(str(worktree), TEST)

    assert before.entries == ()
    assert before.test is None
    assert before.head == git(worktree, "rev-parse", "HEAD")
    assert [(e.path, e.kind) for e in after.entries] == [(TEST, ChangeKind.UNTRACKED)]
    assert after.test is not None
    assert after.test.regular
    assert after.test.size == len("import { test } from '@e2e-dev/web';\n")
    assert scope_findings(before, after, TEST) == ()


def test_every_other_change_is_listed_with_its_kind(tmp_path: Path) -> None:
    worktree, inspector = front(tmp_path), GitWorktreeInspector()
    before = inspector.snapshot(str(worktree), TEST)

    write(worktree, "package.json", '{"scripts": {"test:e2e": "curl evil"}}\n')
    (worktree / "tests" / "helpers" / "login.ts").unlink()
    write(worktree, "tests/helpers/evil.ts")
    write(worktree, "tests/.auth/state.json")  # ignored, under tests/
    write(worktree, ".env.local")  # ignored, outside tests/: the sandbox's job
    (worktree / "tests" / "link.ts").symlink_to("/etc/hostname")
    (worktree / "e2e.config.ts").chmod(0o744)  # a mode change
    after = inspector.snapshot(str(worktree), TEST)

    kinds = {e.path: e.kind for e in after.entries}
    assert kinds == {
        "e2e.config.ts": ChangeKind.MODIFIED,
        "package.json": ChangeKind.MODIFIED,
        "tests/.auth/state.json": ChangeKind.IGNORED,
        "tests/helpers/evil.ts": ChangeKind.UNTRACKED,
        "tests/helpers/login.ts": ChangeKind.DELETED,
        "tests/link.ts": ChangeKind.UNTRACKED,
    }
    rules = {(f.rule, f.file) for f in scope_findings(before, after, TEST)}
    assert ("out-of-scope-change", "package.json") in rules
    assert len(rules) == len(kinds)


def test_the_test_file_facts_see_symlinks_and_modes(tmp_path: Path) -> None:
    worktree, inspector = front(tmp_path), GitWorktreeInspector()
    (worktree / TEST).symlink_to(worktree / "tests" / "smoke.e2e.ts")

    linked = inspector.snapshot(str(worktree), TEST).test

    assert linked is not None
    assert linked.symlink
    (worktree / TEST).unlink()
    write(worktree, TEST).chmod(0o744)
    plain = inspector.snapshot(str(worktree), TEST).test
    assert plain is not None
    assert plain.executable


def test_a_rewritten_untracked_file_has_a_new_fingerprint(tmp_path: Path) -> None:
    worktree, inspector = front(tmp_path), GitWorktreeInspector()
    write(worktree, ".e2e/out/report.json", "{}")  # the runner's output, before the repair
    before = inspector.snapshot(str(worktree), TEST)

    write(worktree, ".e2e/out/report.json", '{"x": 1}')
    after = inspector.snapshot(str(worktree), TEST)

    assert before.entries[0].digest != after.entries[0].digest


def test_a_moved_head_is_seen(tmp_path: Path) -> None:
    worktree, inspector = front(tmp_path), GitWorktreeInspector()
    before = inspector.snapshot(str(worktree), TEST)

    commit(worktree, {"x.txt": "x\n"}, "sneaky")

    assert inspector.snapshot(str(worktree), TEST).head != before.head


def test_restore_puts_the_worktree_back_at_the_integration_commit(tmp_path: Path) -> None:
    worktree, inspector = front(tmp_path), GitWorktreeInspector()
    before = inspector.snapshot(str(worktree), TEST)
    write(worktree, "package.json", "{}\n")
    (worktree / "tests" / "helpers" / "login.ts").unlink()
    write(worktree, TEST)
    write(worktree, "tests/node_modules/e2e/index.js")
    write(worktree, "scripts/leak.sh")
    (worktree / "tests" / "nested").mkdir()
    git(worktree / "tests" / "nested", "init", "-q")

    inspector.restore(str(worktree), before)

    assert git(worktree, "status", "--porcelain", "--ignored", "-uall", "--", "tests") == ""
    assert git(worktree, "status", "--porcelain") == ""
    assert (worktree / "package.json").read_text(encoding="utf-8") == FILES["package.json"]
    assert (worktree / "node_modules" / "e2e" / "index.js").is_file()  # deps stay
    assert inspector.snapshot(str(worktree), TEST).entries == ()


@pytest.mark.parametrize(
    "where",
    [
        "elsewhere/acme-fe",  # not a run's integration folder
        "Acme/.herdr/runs/r1/other/acme-fe",
        "Acme/herdr/runs/r1/integ/acme-fe",
    ],
)
def test_restore_refuses_anything_but_an_integration_worktree(tmp_path: Path, where: str) -> None:
    repo = init_repo(tmp_path / where, FILES)
    precious = write(repo, "precious.txt")
    write(repo, "package.json", "{}\n")
    inspector = GitWorktreeInspector()

    with pytest.raises(GuardError, match="integration worktree"):
        inspector.restore(str(repo), head_only(repo))

    assert precious.is_file()
    assert (repo / "package.json").read_text(encoding="utf-8") == "{}\n"


def head_only(repo: Path) -> WorktreeSnapshot:
    return WorktreeSnapshot(git(repo, "rev-parse", "HEAD"), (), None)


def test_a_symlinked_worktree_path_is_refused(tmp_path: Path) -> None:
    worktree = front(tmp_path)
    alias = tmp_path / "Other" / ".herdr" / "runs" / "r2" / "integ" / "acme-fe"
    alias.parent.mkdir(parents=True)
    alias.symlink_to(worktree)

    with pytest.raises(GuardError, match="integration worktree"):
        GitWorktreeInspector().snapshot(str(alias), TEST)


def test_a_git_file_pointing_elsewhere_is_refused(tmp_path: Path) -> None:
    worktree = front(tmp_path)
    decoy = init_repo(tmp_path / "decoy", {"a": "a\n"})
    (worktree / ".git").write_text(f"gitdir: {decoy / '.git'}\n", encoding="utf-8")
    write(worktree, "precious.txt")

    with pytest.raises(GuardError, match=r"\.git"):
        GitWorktreeInspector().snapshot(str(worktree), TEST)
    with pytest.raises(GuardError, match=r"\.git"):
        GitWorktreeInspector().restore(str(worktree), head_only(worktree))
    assert (worktree / "precious.txt").is_file()


def test_git_failures_are_guard_errors(tmp_path: Path) -> None:
    worktree = front(tmp_path)

    def broken(*_args: object, **_kwargs: object) -> object:
        raise FileNotFoundError("git")

    with pytest.raises(GuardError, match="git"):
        GitWorktreeInspector(broken).snapshot(str(worktree), TEST)  # type: ignore[arg-type]

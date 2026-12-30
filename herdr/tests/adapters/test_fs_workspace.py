"""The filesystem workspace adapters on a real temp parent: repos, docs, store, safety."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest
from support.agent_fakes import FakeCommandRunner

from herdr_kit.adapters.fs_workspace import (
    FilesystemDocSource,
    FilesystemRepoScanner,
    FilesystemWorkspaceStore,
    GitExcludeFile,
)
from herdr_kit.adapters.process import ProcessResult
from herdr_kit.planning.application.ports import DocumentUnreadableError
from herdr_kit.workspace.application.ports import RefusedPathError, RepoLocation
from herdr_kit.workspace.domain.manifest import ManifestFormatError, ParentManifest
from herdr_kit.workspace.domain.signals import Manifest

if TYPE_CHECKING:
    from pathlib import Path

GIT_ENV = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        env={**GIT_ENV, "PATH": "/usr/bin:/bin"},
    )


@pytest.fixture
def parent(tmp_path: Path) -> Path:
    root = tmp_path / "Acme"
    (root / "Acme-be" / ".git").mkdir(parents=True)
    (root / "odd" / ".git").mkdir(parents=True)
    (root / ".hidden" / ".git").mkdir(parents=True)
    (root / "web").mkdir()
    return root


def test_find_repos_lists_direct_git_children_except_ignored_and_hidden(parent: Path) -> None:
    assert FilesystemRepoScanner(parent).find_repos() == [RepoLocation("Acme-be", "Acme-be")]


def test_signals_come_from_the_committed_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in GIT_ENV.items():
        monkeypatch.setenv(key, value)
    repo = tmp_path / "fe"
    write(
        repo / "package.json",
        json.dumps({"dependencies": {"react": "1"}, "scripts": {"test": "jest"}}),
    )
    write(repo / "tests" / "smoke.e2e.ts")
    write(repo / "functions" / "package.json", json.dumps({"dependencies": {"express": "4"}}))
    write(repo / "scripts" / "client-up.sh")
    write(repo / "manifests" / "acme.json", "{}")
    write(repo / "agents" / "qa-tester.md")
    write(repo / "templates" / "findings.md")
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    write(repo / "firebase-export-123" / "data.json")  # untracked noise
    scanner = FilesystemRepoScanner(tmp_path)

    signals = scanner.signals(RepoLocation("fe", "fe"))
    state = scanner.git_state(RepoLocation("fe", "fe"))

    assert signals.files == frozenset(
        {
            "package.json",
            "tests/",
            "tests/smoke.e2e.ts",
            "functions/",
            "functions/package.json",
            "scripts/",
            "scripts/client-up.sh",
            "manifests/",
            "manifests/acme.json",
            "agents/",
            "agents/qa-tester.md",
            "templates/",
            "templates/findings.md",
        }
    )
    assert signals.manifests == (
        Manifest("functions/package.json", frozenset({"express"}), frozenset()),
        Manifest("package.json", frozenset({"react"}), frozenset({"test"})),
    )
    assert state.head_sha is not None
    assert len(state.head_sha) == 40
    assert state.branch == state.base_branch


def test_without_a_commit_signals_fall_back_to_the_working_tree(parent: Path) -> None:
    write(parent / "Acme-be" / "firebase.json", "{}")
    write(parent / "Acme-be" / "node_modules" / "x" / "package.json", "{}")
    runner = FakeCommandRunner(ProcessResult(128, "", "fatal: not a git repository"))

    signals = FilesystemRepoScanner(parent, git=runner).signals(RepoLocation("Acme-be", "Acme-be"))
    state = FilesystemRepoScanner(parent, git=runner).git_state(RepoLocation("Acme-be", "Acme-be"))

    assert signals.files == frozenset({"firebase.json"})
    assert (state.head_sha, state.branch, state.base_branch) == (None, None, None)


def test_the_origin_head_names_the_base_branch(parent: Path) -> None:
    runner = FakeCommandRunner(
        queued=[ProcessResult(0, out, "") for out in ("abc\n", "feat/x\n", "origin/develop\n")]
    )

    state = FilesystemRepoScanner(parent, git=runner).git_state(RepoLocation("Acme-be", "Acme-be"))

    assert (state.head_sha, state.branch, state.base_branch) == ("abc", "feat/x", "develop")


def test_docs_are_the_top_level_files_and_folders_are_listed_apart(parent: Path) -> None:
    write(parent / "AuthKey_TEST.p8", "SECRET-CONTENT-XYZ")
    write(parent / "notes.md")
    write(parent / "web" / "index.html")
    write(parent / "odd" / "tasks.md")
    write(parent / "wt" / "x.md")
    write(parent / "node_modules" / "x.md")
    write(parent / ".atl" / "x.md")
    write(parent / "Acme-be" / "README.md")
    source = FilesystemDocSource(parent)

    assert source.list_docs(frozenset({"Acme-be"})) == ["AuthKey_TEST.p8", "notes.md"]
    assert source.list_folders(frozenset({"Acme-be"})) == ["web"]


def test_a_folder_listing_is_shallow_first_capped_and_skips_ignored_dirs(parent: Path) -> None:
    for name in ("b.html", "a.html", "README.md"):
        write(parent / "web" / name)
    write(parent / "web" / "propiedades" / "casa.html")
    write(parent / "web" / "deep" / "er" / "x" / "y.md")
    write(parent / "web" / "node_modules" / "pkg" / "index.js")
    write(parent / "web" / ".cache" / "z.json")
    source = FilesystemDocSource(parent)

    listing = source.folder_listing("web", limit=4)

    assert listing.files == (
        "web/README.md",
        "web/a.html",
        "web/b.html",
        "web/propiedades/casa.html",
    )
    assert listing.total == 5


def test_symlinks_out_of_the_parent_are_neither_listed_nor_read(
    parent: Path, tmp_path: Path
) -> None:
    outside = write(tmp_path / "outside.md", "private")
    (parent / "link.md").symlink_to(outside)
    (parent / "linked-dir").symlink_to(tmp_path)
    source = FilesystemDocSource(parent)

    assert "link.md" not in source.list_docs(frozenset())
    assert "linked-dir" not in source.list_folders(frozenset())
    write(parent / "web" / "ok.md")
    (parent / "web" / "out.md").symlink_to(outside)
    assert source.folder_listing("web", 10).files == ("web/ok.md",)
    with pytest.raises(RefusedPathError, match="outside"):
        source.read_text("link.md", 100)
    with pytest.raises(RefusedPathError, match="outside"):
        source.content_hash("../outside.md")


@pytest.mark.parametrize("name", ["AuthKey_TEST.p8", ".env", "shot.png"])
def test_secret_and_binary_files_are_refused_even_when_asked(parent: Path, name: str) -> None:
    write(parent / name, "SECRET-CONTENT-XYZ")
    source = FilesystemDocSource(parent)

    with pytest.raises(RefusedPathError, match="never read"):
        source.read_text(name, 100)
    with pytest.raises(RefusedPathError, match="never read"):
        source.content_hash(name)


def test_reads_are_capped_and_nul_bytes_are_refused(parent: Path) -> None:
    write(parent / "big.md", "a" * 1000)
    (parent / "odd.txt").write_bytes(b"text\x00more")
    source = FilesystemDocSource(parent)

    assert source.read_text("big.md", 10) == "a" * 10
    with pytest.raises(RefusedPathError, match="binary content"):
        source.read_text("odd.txt", 100)


def test_store_round_trips_the_manifest_with_sorted_keys(parent: Path) -> None:
    store = FilesystemWorkspaceStore(parent)
    manifest = ParentManifest("Acme", "2026-11-26T12:00:00+00:00", (), ())

    assert store.load_manifest() is None
    store.save_manifest(manifest)
    store.save_digest("Acme-be", "# Acme-be\n")

    assert store.load_manifest() == manifest
    raw = store.manifest_path.read_text(encoding="utf-8")
    assert raw == json.dumps(manifest.to_document(), indent=2, sort_keys=True) + "\n"
    assert store.digest_exists("Acme-be")
    assert (parent / ".herdr" / "context" / "Acme-be.md").read_text(
        encoding="utf-8"
    ) == "# Acme-be\n"


def test_store_rejects_a_corrupt_manifest_and_unsafe_digest_names(parent: Path) -> None:
    store = FilesystemWorkspaceStore(parent)
    write(store.manifest_path, "{not json")

    with pytest.raises(ManifestFormatError):
        store.load_manifest()
    with pytest.raises(ValueError, match="not a usable repo name"):
        store.save_digest("../escape", "x")


def test_repo_files_are_the_committed_tree_and_reads_refuse_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in GIT_ENV.items():
        monkeypatch.setenv(key, value)
    repo = tmp_path / "be"
    write(repo / "README.md", "# be")
    write(repo / ".env.local", "SECRET-CONTENT-XYZ")
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    write(repo / "untracked.md")
    scanner = FilesystemRepoScanner(tmp_path)
    location = RepoLocation("be", "be")

    assert scanner.tracked_files(location) == [".env.local", "README.md"]
    assert scanner.read_text(location, "README.md", 100) == "# be"
    with pytest.raises(RefusedPathError, match="never read"):
        scanner.read_text(location, ".env.local", 100)
    with pytest.raises(RefusedPathError, match="outside"):
        scanner.read_text(location, "../be/../../x.md", 100)


def test_the_exclude_file_is_the_git_path_of_the_parent_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in GIT_ENV.items():
        monkeypatch.setenv(key, value)
    plain = tmp_path / "plain"
    plain.mkdir()
    repo = tmp_path / "Acme"
    repo.mkdir()
    git(repo, "init", "-q")
    exclude = GitExcludeFile(repo)

    assert GitExcludeFile(plain).location() is None
    assert exclude.location() == str(repo / ".git" / "info" / "exclude")
    (repo / ".git" / "info" / "exclude").write_text("# keep\nfoo", encoding="utf-8")
    exclude.append_line(".herdr/")
    assert exclude.read_lines() == ["# keep", "foo", ".herdr/"]
    assert not (repo / ".gitignore").exists()


def test_store_reads_a_digest_by_its_manifest_path(tmp_path: Path) -> None:
    store = FilesystemWorkspaceStore(tmp_path)
    store.save_digest("Acme-be", "# Acme-be\n")

    assert store.read_digest("context/Acme-be.md") == "# Acme-be\n"
    assert store.read_digest("context/missing.md") is None


@pytest.mark.parametrize("path", ["../secret.md", "/etc/passwd", "context/../../x.md"])
def test_store_never_reads_a_digest_outside_its_folder(tmp_path: Path, path: str) -> None:
    (tmp_path / "secret.md").write_text("SECRET", encoding="utf-8")

    assert FilesystemWorkspaceStore(tmp_path / "parent").read_digest(path) is None


def test_store_reads_a_document_of_the_parent_up_to_a_cap(tmp_path: Path) -> None:
    (tmp_path / "project-goals.md").write_text("goals", encoding="utf-8")
    store = FilesystemWorkspaceStore(tmp_path)

    assert store.read_document("project-goals.md", 100) == "goals"
    assert store.read_document("project-goals.md", 3) == "goa"
    assert store.read_document("design-principles.md", 100) is None


@pytest.mark.parametrize("target", ["../private.md", ".env"])
def test_store_refuses_a_document_that_leads_outside_or_to_a_secret(
    tmp_path: Path, target: str
) -> None:
    parent = tmp_path / "parent"
    parent.mkdir()
    (tmp_path / "private.md").write_text("SECRET", encoding="utf-8")
    (parent / ".env").write_text("FOO=SECRET", encoding="utf-8")
    (parent / "project-goals.md").symlink_to(target)

    with pytest.raises(DocumentUnreadableError, match=r"project-goals\.md"):
        FilesystemWorkspaceStore(parent).read_document("project-goals.md", 100)


def test_store_reports_a_document_it_cannot_read(tmp_path: Path) -> None:
    (tmp_path / "project-goals.md").symlink_to("project-goals.md")  # a loop

    with pytest.raises(DocumentUnreadableError, match=r"project-goals\.md"):
        FilesystemWorkspaceStore(tmp_path).read_document("project-goals.md", 100)

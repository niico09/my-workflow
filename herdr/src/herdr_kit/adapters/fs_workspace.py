"""The parent directory on disk: its git repos, its documents and its ``.herdr`` folder.

Safety rules every reader here applies, on top of the use case's own:

* nothing outside the parent is read: symlinks that resolve outside it are skipped,
  symlinked folders are never descended into, and a requested path that resolves
  outside the parent is refused;
* secret-like and binary files (:mod:`herdr_kit.workspace.domain.file_policy`) are
  refused by :meth:`FilesystemDocSource.content_hash` and :meth:`read_text` even if a
  caller asks, and package manifests are parsed for names only.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from herdr_kit.adapters.atomic_file import write_atomic
from herdr_kit.adapters.process import run_process
from herdr_kit.planning.application.ports import DocumentUnreadableError
from herdr_kit.workspace.application.ports import GitState, RefusedPathError, RepoLocation
from herdr_kit.workspace.domain.file_policy import FileClass, classify_path
from herdr_kit.workspace.domain.folders import FolderListing
from herdr_kit.workspace.domain.manifest import ManifestFormatError, ParentManifest
from herdr_kit.workspace.domain.signals import Manifest, RepoSignals

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from herdr_kit.adapters.process import CommandRunner

IGNORED_DIRS = frozenset({"odd", "wt", "node_modules", "__pycache__", "dist", "build", "coverage"})
SIGNAL_DIRS = (
    "functions",
    "tests",
    "test",
    "e2e",
    "src",
    "scripts",
    "manifests",
    "agents",
    "templates",
)
"""Folders whose direct entries count as repo signals (e.g. ``tests/x.e2e.ts``)."""
DOC_DEPTH = 2
"""Repo files walked without git: top-level files plus two folder levels below them."""
MAX_DOCS = 500
MAX_FOLDER_WALK = 10_000
"""Files counted per folder before the walk stops (the listing keeps fewer)."""
_DEPENDENCY_KEYS = ("dependencies", "devDependencies", "peerDependencies")


def _inside(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root)


def _skipped_dir(entry: Path) -> bool:
    return entry.name.startswith(".") or entry.name in IGNORED_DIRS or entry.is_symlink()


class FilesystemRepoScanner:
    def __init__(self, parent: Path, git: CommandRunner = run_process) -> None:
        self._parent = parent.resolve()
        self._git = git

    def find_repos(self) -> list[RepoLocation]:
        repos: list[RepoLocation] = []
        for entry in sorted(self._parent.iterdir()):
            if entry.is_dir() and not _skipped_dir(entry) and (entry / ".git").exists():
                repos.append(RepoLocation(entry.name, entry.name))
        return repos

    def signals(self, repo: RepoLocation) -> RepoSignals:
        """Signals of the committed tree (``git ls-tree``), so build output, exports and
        ignored files never change a fingerprint; the working tree when git cannot answer.
        """
        root = self._parent / repo.path
        paths = self.tracked_files(repo)
        files: set[str] = set()
        manifests: list[Manifest] = []
        for path in paths:
            parts = list(PurePosixPath(path).parts)
            files.add(parts[0] + ("/" if len(parts) > 1 else ""))
            if parts[0] in SIGNAL_DIRS and len(parts) > 1:
                files.add("/".join(parts[:2]) + ("/" if len(parts) > 2 else ""))  # noqa: PLR2004
            if parts[-1] == "package.json" and len(parts) <= 2:  # noqa: PLR2004
                manifest = _read_package_json(root, path)
                if manifest is not None:
                    manifests.append(manifest)
        return RepoSignals(frozenset(files), tuple(sorted(manifests, key=lambda m: m.path)))

    def tracked_files(self, repo: RepoLocation) -> list[str]:
        root = self._parent / repo.path
        out = self._git_out(str(root), "ls-tree", "-r", "--name-only", "HEAD")
        return out.splitlines() if out else list(_walk_files(root, root, depth=0))

    def read_text(self, repo: RepoLocation, path: str, max_bytes: int) -> str:
        return _read_capped(_readable(self._parent / repo.path, path), path, max_bytes)

    def git_state(self, repo: RepoLocation) -> GitState:
        root = str(self._parent / repo.path)
        head = self._git_out(root, "rev-parse", "HEAD")
        branch = self._git_out(root, "rev-parse", "--abbrev-ref", "HEAD")
        remote_head = self._git_out(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
        base = remote_head.removeprefix("origin/") if remote_head else branch
        return GitState(head, branch if branch != "HEAD" else None, base)

    def _git_out(self, root: str, *args: str) -> str | None:
        try:
            result = self._git(
                ["git", "-C", root, "-c", "core.quotePath=false", *args], timeout_s=30
            )
        except FileNotFoundError, OSError:
            return None
        out = result.stdout.strip()
        return out if result.returncode == 0 and out else None


def _walk_files(root: Path, folder: Path, depth: int) -> Iterator[str]:
    """Repo files near the root when git cannot list them (no commit yet)."""
    for entry in sorted(folder.iterdir()):
        if entry.is_dir():
            if not _skipped_dir(entry) and depth < DOC_DEPTH:
                yield from _walk_files(root, entry, depth + 1)
        elif entry.is_file():
            yield entry.relative_to(root).as_posix()


def _read_package_json(root: Path, rel: str) -> Manifest | None:
    """Dependency and script names of ``root/rel``; ``None`` when unreadable or unsafe."""
    path = root / rel
    if path.is_symlink() or not path.is_file() or not _inside(path, root.resolve()):
        return None
    try:
        document: object = json.loads(path.read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, json.JSONDecodeError:
        return None
    if not isinstance(document, dict):
        return None
    package = cast("Mapping[str, object]", document)
    names: set[str] = set()
    for key in _DEPENDENCY_KEYS:
        section = package.get(key)
        if isinstance(section, dict):
            names |= set(cast("Mapping[str, object]", section))
    scripts = package.get("scripts")
    script_names: set[str] = (
        set(cast("Mapping[str, object]", scripts)) if isinstance(scripts, dict) else set()
    )
    return Manifest(rel, frozenset(names), frozenset(script_names))


class FilesystemDocSource:
    def __init__(self, parent: Path, max_docs: int = MAX_DOCS) -> None:
        self._parent = parent.resolve()
        self._max_docs = max_docs

    def list_docs(self, excluded: frozenset[str]) -> list[str]:
        found = [
            entry.name
            for entry in sorted(self._parent.iterdir())
            if entry.is_file() and entry.name not in excluded and _inside(entry, self._parent)
        ]
        return found[: self._max_docs]

    def list_folders(self, excluded: frozenset[str]) -> list[str]:
        return [
            entry.name
            for entry in sorted(self._parent.iterdir())
            if entry.is_dir() and not _skipped_dir(entry) and entry.name not in excluded
        ]

    def folder_listing(self, folder: str, limit: int) -> FolderListing:
        """Breadth-first, sorted within each level, so the top of the folder comes first."""
        root = self._parent / folder
        files: list[str] = []
        total = 0
        level = [root] if root.is_dir() and not _skipped_dir(root) else []
        while level and total < MAX_FOLDER_WALK:
            next_level: list[Path] = []
            for directory in level:
                for entry in sorted(directory.iterdir()):
                    if entry.is_dir():
                        if not _skipped_dir(entry):
                            next_level.append(entry)
                    elif entry.is_file() and _inside(entry, self._parent):
                        total += 1
                        if len(files) < limit:
                            files.append(entry.relative_to(self._parent).as_posix())
            level = next_level
        return FolderListing(folder, tuple(files), total)

    def content_hash(self, path: str) -> str:
        digest = hashlib.sha256()
        with _readable(self._parent, path).open("rb") as handle:
            for block in iter(lambda: handle.read(65536), b""):
                digest.update(block)
        return digest.hexdigest()

    def read_text(self, path: str, max_bytes: int) -> str:
        return _read_capped(_readable(self._parent, path), path, max_bytes)


def _readable(root: Path, path: str) -> Path:
    """``root/path`` when the file policy allows reading it and it stays inside ``root``."""
    file_class = classify_path(path)
    if file_class in {FileClass.SECRET, FileClass.BINARY}:
        raise RefusedPathError(f"{path}: {file_class.value} files are never read")
    resolved_root = root.resolve()
    target = resolved_root / PurePosixPath(path)
    if not _inside(target, resolved_root):
        raise RefusedPathError(f"{path}: resolves outside the parent directory")
    return target


def _read_capped(target: Path, path: str, max_bytes: int) -> str:
    with target.open("rb") as handle:
        data = handle.read(max_bytes)
    if b"\x00" in data:
        raise RefusedPathError(f"{path}: binary content")
    return data.decode("utf-8", errors="replace")


class FilesystemWorkspaceStore:
    """``<parent>/.herdr/manifest.json`` and ``<parent>/.herdr/context/<repo>.md``, plus the
    parent's own documents the planner asks for by name."""

    def __init__(self, parent: Path) -> None:
        self._root = parent.resolve() / ".herdr"

    @property
    def manifest_path(self) -> Path:
        return self._root / "manifest.json"

    def _digest_path(self, name: str) -> Path:
        if not name or "/" in name or name.startswith("."):
            raise ValueError(f"not a usable repo name for a digest file: {name!r}")
        return self._root / "context" / f"{name}.md"

    def load_manifest(self) -> ParentManifest | None:
        try:
            raw = self.manifest_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            document: object = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ManifestFormatError(f"{self.manifest_path}: invalid JSON: {exc}") from exc
        return ParentManifest.from_document(document)

    def save_manifest(self, manifest: ParentManifest) -> None:
        text = json.dumps(manifest.to_document(), indent=2, sort_keys=True, ensure_ascii=False)
        write_atomic(self.manifest_path, text + "\n")

    def digest_exists(self, name: str) -> bool:
        return self._digest_path(name).is_file()

    def save_digest(self, name: str, text: str) -> None:
        write_atomic(self._digest_path(name), text)

    def read_digest(self, digest_path: str) -> str | None:
        """A digest by its manifest path (relative to ``.herdr``); ``None`` when it is
        missing or the path leads outside ``.herdr``."""
        target = (self._root / digest_path).resolve()
        if not target.is_relative_to(self._root):
            return None
        try:
            return target.read_text(encoding="utf-8")
        except FileNotFoundError, IsADirectoryError:
            return None

    def read_document(self, name: str, max_bytes: int) -> str | None:
        """See ``ParentContext.read_document``; a symlink is judged by the file it leads to."""
        parent = self._root.parent
        try:
            target = _readable(parent, name).resolve(strict=True)
            real = target.relative_to(parent).as_posix()
            return _read_capped(_readable(parent, real), real, max_bytes)
        except FileNotFoundError:
            return None
        except (RefusedPathError, OSError) as exc:
            raise DocumentUnreadableError(f"cannot read {parent / name}: {exc}") from exc


class GitExcludeFile:
    """``$(git rev-parse --git-path info/exclude)`` of the parent, when it is a work tree."""

    def __init__(self, parent: Path, git: CommandRunner = run_process) -> None:
        self._parent = parent.resolve()
        self._git = git

    def _git_out(self, *args: str) -> str | None:
        try:
            result = self._git(["git", "-C", str(self._parent), *args], timeout_s=30)
        except OSError:
            return None
        out = result.stdout.strip()
        return out if result.returncode == 0 and out else None

    def _path(self) -> Path | None:
        if self._git_out("rev-parse", "--is-inside-work-tree") != "true":
            return None
        raw = self._git_out("rev-parse", "--git-path", "info/exclude")
        if raw is None:
            return None
        path = Path(raw)
        return path if path.is_absolute() else self._parent / path

    def location(self) -> str | None:
        path = self._path()
        return str(path) if path is not None else None

    def read_lines(self) -> list[str]:
        path = self._path()
        if path is None or not path.is_file():
            return []
        return path.read_text(encoding="utf-8", errors="replace").splitlines()

    def append_line(self, line: str) -> None:
        path = self._path()
        if path is None:
            raise FileNotFoundError(f"{self._parent}: not inside a git work tree")
        path.parent.mkdir(parents=True, exist_ok=True)
        current = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        separator = "" if not current or current.endswith("\n") else "\n"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{separator}{line}\n")

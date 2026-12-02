"""Ports the workspace use cases depend on; adapters implement them.

Every path crossing these ports is relative to the parent directory, POSIX-style.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from herdr_kit.workspace.domain.folders import FolderListing
    from herdr_kit.workspace.domain.manifest import ParentManifest
    from herdr_kit.workspace.domain.signals import RepoSignals


class RefusedPathError(Exception):
    """A port was asked to read a file the file policy forbids (secret or binary)."""


@dataclass(frozen=True, slots=True)
class RepoLocation:
    name: str
    path: str


@dataclass(frozen=True, slots=True)
class GitState:
    head_sha: str | None
    branch: str | None
    base_branch: str | None
    """The remote's default branch when known, else the current branch."""


class RepoScanner(Protocol):
    def find_repos(self) -> list[RepoLocation]:
        """Git repositories directly under the parent, sorted by name."""
        ...

    def signals(self, repo: RepoLocation) -> RepoSignals: ...

    def git_state(self, repo: RepoLocation) -> GitState: ...


class RepoFiles(Protocol):
    """Read access to a repo's committed files, for bundles given to tool-less agents."""

    def tracked_files(self, repo: RepoLocation) -> list[str]:
        """Repo-relative paths of the committed tree (the working tree near the root when
        there is no commit yet)."""
        ...

    def read_text(self, repo: RepoLocation, path: str, max_bytes: int) -> str:
        """The first ``max_bytes`` of a repo file decoded as UTF-8 (lossy).

        Raises :class:`RefusedPathError` for secrets, binaries and paths outside the repo.
        """
        ...


class DocSource(Protocol):
    def list_docs(self, excluded: frozenset[str]) -> list[str]:
        """Files directly in the parent, minus ``excluded`` names.

        Never follows symlinks out of the parent.
        """
        ...

    def list_folders(self, excluded: frozenset[str]) -> list[str]:
        """Top-level folder names, minus ``excluded`` (the repos), hidden folders, symlinks
        and ignored names (``odd``, ``wt``, ``node_modules``...)."""
        ...

    def folder_listing(self, folder: str, limit: int) -> FolderListing:
        """The files under ``folder`` (names only), shallowest first, at most ``limit``
        kept; ignored, hidden and symlinked sub-folders are skipped."""
        ...

    def content_hash(self, path: str) -> str:
        """sha256 of the file. Raises :class:`RefusedPathError` for secrets and binaries."""
        ...

    def read_text(self, path: str, max_bytes: int) -> str:
        """The first ``max_bytes`` decoded as UTF-8 (lossy).

        Raises :class:`RefusedPathError` for secrets and binaries.
        """
        ...


class ExcludeFile(Protocol):
    """The parent repo's local exclude file (``.git/info/exclude``), if any."""

    def location(self) -> str | None:
        """Its path, ``None`` when the parent is not inside a git work tree."""
        ...

    def read_lines(self) -> list[str]:
        """Its lines (empty when the file does not exist yet)."""
        ...

    def append_line(self, line: str) -> None:
        """Append ``line`` on a line of its own, creating the file if needed."""
        ...


class WorkspaceStore(Protocol):
    """``<parent>/.herdr``: the manifest and one context digest per repo."""

    def load_manifest(self) -> ParentManifest | None:
        """The stored manifest, ``None`` when absent.

        Raises ``ManifestFormatError`` when it exists but cannot be trusted.
        """
        ...

    def save_manifest(self, manifest: ParentManifest) -> None: ...

    def digest_exists(self, name: str) -> bool: ...

    def save_digest(self, name: str, text: str) -> None: ...

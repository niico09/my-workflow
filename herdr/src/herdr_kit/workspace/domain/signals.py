"""What a scanner observed about one repository, before any interpretation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True, slots=True)
class Manifest:
    """One package manifest (``package.json``) found in the repo: names only, no values."""

    path: str
    """Repo-relative POSIX path, e.g. ``functions/package.json``."""
    dependencies: frozenset[str]
    """Runtime and dev dependency names."""
    scripts: frozenset[str]
    """Script names (their command lines are not kept)."""

    @property
    def folder(self) -> str:
        """The manifest's folder relative to the repo root (``""`` for the root)."""
        parent = PurePosixPath(self.path).parent.as_posix()
        return "" if parent == "." else parent


@dataclass(frozen=True, slots=True)
class RepoSignals:
    """Repo-relative paths seen near the root (folders end with ``/``) and manifests."""

    files: frozenset[str]
    manifests: tuple[Manifest, ...] = ()

    def has(self, path: str) -> bool:
        return path in self.files

    def digest(self) -> str:
        """A stable hash of the signals: equal signals always hash the same."""
        document = {
            "files": sorted(self.files),
            "manifests": [
                [m.path, sorted(m.dependencies), sorted(m.scripts)]
                for m in sorted(self.manifests, key=lambda m: m.path)
            ],
        }
        canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

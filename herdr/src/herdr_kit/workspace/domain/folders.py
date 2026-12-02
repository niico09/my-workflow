"""Non-repo folders of the parent, indexed as one manifest entry each.

A folder such as a static site holds dozens of files that are worth nothing one by one
to an agent; what it needs is one line saying what the folder is. That line comes from
a bounded bundle: the listing (names only) plus a few small prose files and the names
in a ``package.json``. Secret-like and binary files never enter the bundle.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, cast

from herdr_kit.workspace.domain.file_policy import FileClass, classify_path, is_secret_path

if TYPE_CHECKING:
    from collections.abc import Mapping

MAX_FOLDER_FILES = 200
"""Files a listing keeps (shallowest first); the rest are only counted."""
MAX_BUNDLE_PROSE = 3
MAX_LISTED_EXTENSIONS = 6
_NOTABLE_STEMS = frozenset(
    {"readme", "build", "package", "index", "main", "makefile", "dockerfile", "app"}
)
_MANIFEST = "package.json"


@dataclass(frozen=True, slots=True)
class FolderListing:
    folder: str
    """Top-level folder name, e.g. ``web``."""
    files: tuple[str, ...]
    """Parent-relative POSIX paths, shallowest first, at most :data:`MAX_FOLDER_FILES`."""
    total: int
    """Files seen in the folder (can exceed ``len(files)``)."""

    @property
    def path(self) -> str:
        """The manifest entry path: the folder name with a trailing slash."""
        return f"{self.folder}/"

    @property
    def visible(self) -> tuple[str, ...]:
        """Listed files whose names may be shown (secret-like names are hidden)."""
        return tuple(p for p in self.files if not is_secret_path(p))

    @property
    def secret_count(self) -> int:
        return len(self.files) - len(self.visible)


def _depth(listing: FolderListing, path: str) -> int:
    return len(PurePosixPath(path).relative_to(listing.folder).parts) - 1


def _is_readme(path: str) -> bool:
    return PurePosixPath(path).name.lower().startswith("readme")


def bundle_files(listing: FolderListing) -> tuple[str, ...]:
    """Files whose content may go into the folder's summary: up to
    :data:`MAX_BUNDLE_PROSE` prose files (READMEs first, shallowest first), then the
    shallowest ``package.json``. Never secret-like or binary files.
    """
    prose = sorted(
        (p for p in listing.files if classify_path(p) is FileClass.SUMMARIZABLE),
        key=lambda p: (not _is_readme(p), _depth(listing, p), p),
    )[:MAX_BUNDLE_PROSE]
    manifests = sorted(
        (
            p
            for p in listing.files
            if PurePosixPath(p).name == _MANIFEST and classify_path(p) is FileClass.OTHER
        ),
        key=lambda p: (_depth(listing, p), p),
    )
    return (*prose, *manifests[:1])


def folder_fingerprint(listing: FolderListing, hashes: Mapping[str, str]) -> str:
    """Hash of the listing and of the bundle files' content hashes."""
    document = {"files": list(listing.files), "total": listing.total, "hashes": dict(hashes)}
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _extension(path: str) -> str:
    return PurePosixPath(path).suffix.lower() or "(no extension)"


def describe_folder(listing: FolderListing) -> str:
    """A deterministic one-line description: counts by extension and notable files."""
    counts = Counter(_extension(p) for p in listing.visible)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    parts = [f"{n} {ext}" for ext, n in ranked[:MAX_LISTED_EXTENSIONS]]
    text = f"Folder with {listing.total} files: {', '.join(parts) or 'none listed'}."
    notable = sorted(
        PurePosixPath(p).name
        for p in listing.visible
        if _depth(listing, p) == 0 and PurePosixPath(p).stem.lower() in _NOTABLE_STEMS
    )
    if notable:
        text += f" Notable: {', '.join(notable)}."
    if listing.secret_count:
        plural = "s" if listing.secret_count > 1 else ""
        text += f" {listing.secret_count} secret-like file{plural} not read."
    if listing.total > len(listing.files):
        text += f" (listing capped at {len(listing.files)} of {listing.total})"
    return text


def package_outline(text: str) -> str | None:
    """The package name and script names of a ``package.json`` (never script bodies)."""
    try:
        document: object = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(document, dict):
        return None
    package = cast("Mapping[str, object]", document)
    name = package.get("name")
    scripts = package.get("scripts")
    script_names = (
        sorted(cast("Mapping[str, object]", scripts)) if isinstance(scripts, dict) else []
    )
    parts = [f"name: {name}"] if isinstance(name, str) else []
    if script_names:
        parts.append(f"scripts: {', '.join(script_names)}")
    return "; ".join(parts) or None

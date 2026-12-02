"""A bounded, pre-filtered text bundle handed to a tool-less agent in its prompt.

The bundle is the only material such an agent sees, so it is built from names and
selected file heads only, under a hard byte budget. Secret-like paths are dropped here
as a last guard even if a caller passed them in.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from herdr_kit.workspace.domain.file_policy import FileClass, classify_path, is_secret_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

TRUNCATED = "\n[...truncated]"
_GUIDES = frozenset({"readme.md", "readme", "readme.txt", "claude.md", "agents.md"})
_MANIFESTS = frozenset(
    {
        "package.json", "pyproject.toml", "requirements.txt", "pom.xml", "build.gradle",
        "build.gradle.kts", "go.mod", "cargo.toml", "composer.json", "gemfile",
    }
)  # fmt: skip
_ENTRY_STEMS = frozenset({"index", "main", "app", "server"})
_ENTRY_DIRS = frozenset({"", "src", "functions", "app", "server"})
_CODE_SUFFIXES = frozenset(
    {".ts", ".tsx", ".js", ".jsx", ".mjs", ".py", ".java", ".kt", ".go", ".rs", ".dart"}
)
MAX_DOCS_PICKED = 5
MAX_MANIFESTS_PICKED = 6
MAX_ENTRIES_PICKED = 5


@dataclass(frozen=True, slots=True)
class BundlePick:
    """A tracked file whose head may go into a repo bundle, and how many bytes of it."""

    path: str
    max_bytes: int


@dataclass(frozen=True, slots=True)
class BundleFile:
    """One file head already read (and capped) by the caller."""

    path: str
    text: str


def _fit(text: str, budget: int) -> str:
    """``text`` cut so its UTF-8 encoding takes at most ``budget`` bytes."""
    data = text.encode()
    if len(data) <= budget:
        return text
    marker = TRUNCATED.encode()
    if budget <= len(marker):
        return ""
    return data[: budget - len(marker)].decode("utf-8", errors="ignore") + TRUNCATED


def render_bundle(
    tree: Sequence[str],
    files: Sequence[BundleFile],
    max_bytes: int,
    total: int | None = None,
) -> str:
    """The tree listing, then each file in a fenced block, within ``max_bytes`` bytes.

    ``total`` is how many files exist when ``tree`` shows only part of them.
    """
    shown = [path for path in tree if not is_secret_path(path)]
    count = f"({len(shown)} of {total} files listed)" if total is not None else ""
    sections = [f"## Files {count}".rstrip(), *(f"- {path}" for path in shown), ""]
    text = _fit("\n".join(sections), max_bytes)
    for item in files:
        if is_secret_path(item.path):
            continue
        remaining = max_bytes - len(text.encode())
        block = f"\n### {item.path}\n```\n{item.text.rstrip()}\n```\n"
        piece = _fit(block, remaining)
        if not piece:
            break
        text += piece
        if piece != block:
            break
    return text


def _depth(path: str) -> int:
    return len(PurePosixPath(path).parts) - 1


def tree_order(paths: Iterable[str]) -> list[str]:
    """Shallowest first, then by name: the top of a tree says the most."""
    return sorted(paths, key=lambda p: (_depth(p), p))


def _is_guide(path: str) -> bool:
    return _depth(path) == 0 and PurePosixPath(path).name.lower() in _GUIDES


def _is_doc(path: str) -> bool:
    pure = PurePosixPath(path)
    return _depth(path) == 1 and pure.parts[0].lower() == "docs" and pure.suffix == ".md"


def _is_manifest(path: str) -> bool:
    return _depth(path) <= 1 and PurePosixPath(path).name.lower() in _MANIFESTS


def _is_entry_point(path: str) -> bool:
    pure = PurePosixPath(path)
    folder = "" if _depth(path) == 0 else pure.parts[0]
    return (
        _depth(path) <= 1
        and folder in _ENTRY_DIRS
        and pure.stem.lower() in _ENTRY_STEMS
        and pure.suffix.lower() in _CODE_SUFFIXES
    )


_GROUPS: tuple[tuple[Callable[[str], bool], int, int], ...] = (
    (_is_guide, 3, 8 * 1024),
    (_is_doc, MAX_DOCS_PICKED, 3 * 1024),
    (_is_manifest, MAX_MANIFESTS_PICKED, 4 * 1024),
    (_is_entry_point, MAX_ENTRIES_PICKED, 3 * 1024),
)
"""(matcher, how many files, bytes per file), in bundle order."""


def repo_bundle_picks(tracked: Iterable[str]) -> tuple[BundlePick, ...]:
    """Guides (README, CLAUDE.md, AGENTS.md), ``docs/*.md``, manifests, entry points.

    Secret-like and binary files are never picked.
    """
    readable = tree_order(
        p for p in tracked if classify_path(p) in {FileClass.SUMMARIZABLE, FileClass.OTHER}
    )
    picks: list[BundlePick] = []
    taken: set[str] = set()
    for matches, limit, max_bytes in _GROUPS:
        group = [p for p in readable if p not in taken and matches(p)][:limit]
        picks += [BundlePick(p, max_bytes) for p in group]
        taken.update(group)
    return tuple(picks)

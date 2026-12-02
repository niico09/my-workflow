"""``parents.<p>.verification.copy_files``: the gitignored files (``.env``) a verification
may copy from the owner's checkouts into its integration worktrees.

An allowlist, validated before anything is copied: paths relative to the parent, never
absolute, never with ``..``, never twice, never a production file (any component whose
name contains ``prod``, case-insensitive), and always inside a backend or frontend repo
registered for that parent. A parent without the key copies nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, cast

from herdr_kit.flow.domain.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Mapping

type JsonObject = Mapping[str, object]

DEV_SIDES = frozenset({"back", "front"})
PRODUCTION_MARK = "prod"


@dataclass(frozen=True, slots=True)
class EnvCopy:
    """One allowlisted file: which dev repo owns it and where it sits."""

    repo: str
    """The repo key in flow.json."""
    path: str
    """As configured: relative to the parent (``Acme-fe/.env``)."""
    in_repo: str
    """Relative to the repo's checkout, so also to its integration worktree (``.env``)."""


def _as_object(value: object) -> JsonObject | None:
    return cast("JsonObject", value) if isinstance(value, dict) else None


def copy_files(parent_key: str, parent: JsonObject, repos: JsonObject) -> tuple[EnvCopy, ...]:
    """The validated allowlist of ``parents.<parent_key>`` (``parent`` is its entry).

    Raises:
        ConfigError: the key has the wrong shape or an entry is unsafe (see the module).
    """
    where = f"parents.{parent_key}.verification"
    raw = parent.get("verification")
    if raw is None:
        return ()
    verification = _as_object(raw)
    if verification is None:
        raise ConfigError(f"{where}: must be an object")
    entries = verification.get("copy_files", [])
    if not isinstance(entries, list):
        raise ConfigError(f"{where}.copy_files: must be a list of paths")
    owners = _dev_repos(parent, repos)
    copies: list[EnvCopy] = []
    seen: set[str] = set()
    for entry in cast("list[object]", entries):
        relative = _relative(entry, f"{where}.copy_files")
        if str(relative) in seen:
            raise ConfigError(f"{where}.copy_files: {str(relative)!r} is listed twice")
        seen.add(str(relative))
        copies.append(_owned(relative, parent, owners, parent_key, f"{where}.copy_files"))
    return tuple(copies)


def _relative(entry: object, where: str) -> PurePosixPath:
    if not isinstance(entry, str):
        raise ConfigError(f"{where}: must be a list of paths")
    path = PurePosixPath(entry)
    if not entry.strip() or path.is_absolute() or not path.parts:
        raise ConfigError(f"{where}: {entry!r} is not a relative path inside the parent")
    if ".." in path.parts:
        raise ConfigError(f"{where}: {entry!r} must not contain '..'")
    if any(PRODUCTION_MARK in part.lower() for part in path.parts):
        raise ConfigError(f"{where}: {entry!r} looks like a production file; never copied")
    return path


def _dev_repos(parent: JsonObject, repos: JsonObject) -> dict[str, PurePosixPath]:
    """``repo key -> checkout`` of the parent's backend and frontend repos."""
    listed = parent.get("repos")
    keys = cast("list[object]", listed) if isinstance(listed, list) else []
    owners: dict[str, PurePosixPath] = {}
    for key in keys:
        entry = _as_object(repos.get(key)) if isinstance(key, str) else None
        if entry is None or entry.get("side") not in DEV_SIDES:
            continue
        path = entry.get("path")
        if isinstance(key, str) and isinstance(path, str) and path:
            owners[key] = PurePosixPath(path)
    return owners


def _owned(
    relative: PurePosixPath,
    parent: JsonObject,
    owners: dict[str, PurePosixPath],
    parent_key: str,
    where: str,
) -> EnvCopy:
    root = parent.get("path")
    absolute = PurePosixPath(root) / relative if isinstance(root, str) else None
    for key, checkout in sorted(owners.items()):
        if absolute is not None and absolute.is_relative_to(checkout) and absolute != checkout:
            return EnvCopy(key, str(relative), str(absolute.relative_to(checkout)))
    raise ConfigError(
        f"{where}: {str(relative)!r} is not inside a backend or frontend repo of parent "
        f"{parent_key!r}"
    )

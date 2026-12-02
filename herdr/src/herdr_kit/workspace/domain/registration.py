"""Merge a profiled parent and its repos into a ``flow.json`` document.

The merge only ever adds: a new repo entry, a new parent entry, or a field an existing
entry lacks. It never changes or removes a value that is already there, so a
hand-tuned config survives any number of ``herdr-init --register`` runs. A repo is
recognized under any key whose ``path`` matches; a new repo whose key or agent names
would clash with existing ones is skipped and reported instead. Only development repos
(backend or frontend, and not a QA harness) are ever registered; the caller leaves the
rest out and reports them through :attr:`Registration.skipped`.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, cast

from herdr_kit.flow.domain.flow_key import MAX_AGENT_NAME
from herdr_kit.workspace.domain.classification import RepoKind

if TYPE_CHECKING:
    from collections.abc import Mapping

type JsonObject = dict[str, object]

_SIDES = {RepoKind.BACKEND: "back", RepoKind.FRONTEND: "front"}


class RegistrationError(Exception):
    """The existing config does not have the shape a merge needs."""


@dataclass(frozen=True, slots=True)
class RepoRegistration:
    key: str
    path: str
    """Absolute path of the repo's main checkout."""
    side: str


@dataclass(frozen=True, slots=True)
class Registration:
    parent_key: str
    parent_path: str
    repos: tuple[RepoRegistration, ...]
    skipped: tuple[str, ...] = ()
    """Repos left out before the merge (not development repos), with the reason."""


@dataclass(frozen=True, slots=True)
class MergeResult:
    document: JsonObject
    changes: tuple[str, ...]
    """One line per added entry or field, e.g. ``+ repos.acme-be.side``."""
    skipped: tuple[str, ...]
    """Repos left out, with the reason."""


def side_of(kinds: tuple[RepoKind, ...]) -> str | None:
    """``back``/``front`` for development repos; ``None`` for anything herdr-flow must
    not drive (QA harnesses, e2e-only, libraries, infra, unknown)."""
    if RepoKind.QA in kinds:
        return None
    return next((_SIDES[k] for k in kinds if k in _SIDES), None)


def repo_defaults(key: str) -> JsonObject:
    return {"worker": f"{key}-1", "gates": {"qa": f"{key}-qa", "review": f"{key}-review"}}


def _object(value: object, where: str) -> JsonObject:
    if not isinstance(value, dict):
        raise RegistrationError(f"{where} must be a JSON object")
    return cast("JsonObject", value)


def _same_path(left: object, right: str) -> bool:
    return isinstance(left, str) and PurePosixPath(left) == PurePosixPath(right)


def _agent_names(repos: Mapping[str, object]) -> set[str]:
    names: set[str] = set()
    for entry in repos.values():
        if not isinstance(entry, dict):
            continue
        fields = cast("JsonObject", entry)
        worker, gates = fields.get("worker"), fields.get("gates")
        if isinstance(worker, str):
            names.add(worker.strip())
        if isinstance(gates, dict):
            names |= {a.strip() for a in cast("JsonObject", gates).values() if isinstance(a, str)}
    return names


class _Merge:
    def __init__(self, document: JsonObject) -> None:
        self.document = document
        self.repos = _object(document.setdefault("repos", {}), "'repos'")
        self.parents = _object(document.setdefault("parents", {}), "'parents'")
        self.changes: list[str] = []
        self.skipped: list[str] = []

    def add_missing(self, where: str, entry: JsonObject, fields: Mapping[str, object]) -> None:
        for name, value in fields.items():
            if name not in entry:
                entry[name] = value
                self.changes.append(f"+ {where}.{name}")

    def repo(self, repo: RepoRegistration, parent_key: str) -> str | None:
        """Register one repo; return the key it lives under, ``None`` when skipped."""
        fields: JsonObject = {"path": repo.path, "parent": parent_key, "side": repo.side}
        key = self._existing_key(repo)
        if key is not None:
            self.add_missing(f"repos.{key}", cast("JsonObject", self.repos[key]), fields)
            return key
        if repo.key in self.repos:
            taken = self.repos[repo.key]
            path = cast("JsonObject", taken).get("path") if isinstance(taken, dict) else None
            self.skipped.append(f"{repo.key}: key already used for {path}")
            return None
        entry = repo_defaults(repo.key)
        agents = [cast("str", entry["worker"]), *cast("dict[str, str]", entry["gates"]).values()]
        too_long = next((a for a in agents if len(a) > MAX_AGENT_NAME), None)
        if too_long is not None:
            self.skipped.append(
                f"{repo.key}: agent name {too_long} exceeds {MAX_AGENT_NAME} characters"
            )
            return None
        taken_names = _agent_names(self.repos)
        clash = next((a for a in agents if a in taken_names), None)
        if clash is not None:
            self.skipped.append(f"{repo.key}: agent name {clash} is already used")
            return None
        self.repos[repo.key] = {**entry, **fields}
        self.changes.append(f"+ repos.{repo.key}")
        return repo.key

    def _existing_key(self, repo: RepoRegistration) -> str | None:
        """The key of the entry for this checkout: same key with no or the same path,
        else any key with the same path."""
        own = self.repos.get(repo.key)
        if isinstance(own, dict):
            path = cast("JsonObject", own).get("path")
            if path is None or _same_path(path, repo.path):
                return repo.key
        for key, entry in self.repos.items():
            if isinstance(entry, dict) and _same_path(
                cast("JsonObject", entry).get("path"), repo.path
            ):
                return key
        return None

    def parent(self, registration: Registration, keys: dict[str, str]) -> None:
        fields: JsonObject = {"path": registration.parent_path, "repos": sorted(keys.values())}
        for side in ("back", "front"):
            owners = [keys[r.key] for r in registration.repos if r.side == side and r.key in keys]
            if len(owners) == 1:
                fields[side] = owners[0]
        existing = self.parents.get(registration.parent_key)
        if existing is None:
            self.parents[registration.parent_key] = fields
            self.changes.append(f"+ parents.{registration.parent_key}")
            return
        where = f"parents.{registration.parent_key}"
        self.add_missing(where, _object(existing, f"'{where}'"), fields)


def merge_registration(document: object | None, registration: Registration) -> MergeResult:
    """Merge ``registration`` into a copy of ``document`` (``None``: no config yet).

    Raises:
        RegistrationError: the document, its ``repos`` or its ``parents`` is not an object.
    """
    base = {} if document is None else copy.deepcopy(_object(document, "the config"))
    merge = _Merge(base)
    keys: dict[str, str] = {}
    for repo in registration.repos:
        key = merge.repo(repo, registration.parent_key)
        if key is not None:
            keys[repo.key] = key
    merge.parent(registration, keys)
    skipped = (*registration.skipped, *merge.skipped)
    return MergeResult(merge.document, tuple(merge.changes), skipped)

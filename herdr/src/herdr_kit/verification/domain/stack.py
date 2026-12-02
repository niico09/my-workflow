"""The QA stack: a QA harness (qa-lab) brought up against the integration worktrees.

Pure helpers over a client manifest (``manifests/<client>.json``, a JSON object):
:func:`rewrite_manifest` points ``repos.be.local``/``repos.fe.local`` at the
integration worktrees and changes nothing else (service ``cwd``s are templated as
``{repo.be.local}``, so they follow); :func:`declared_ports` lists every port the
manifest names, to refuse a run while another stack holds one of them.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

type Json = dict[str, object]

SIDE_KEYS: Mapping[str, str] = {"back": "be", "front": "fe"}
"""A development repo's side -> its ``repos.<key>`` entry in a QA manifest."""
_PLACEHOLDER = re.compile(r"\{repo\.(?P<side>[a-z]+)\.local\}")
_PORT_KEYS = frozenset({"port", "port_free_check"})


class StackConfigError(Exception):
    """The QA harness or its client manifest cannot drive this run."""


@dataclass(frozen=True, slots=True)
class QaTarget:
    """The parent's QA harness, as the verification drives it."""

    key: str
    checkout: str
    """Absolute path of the harness repo's checkout (a worktree is added from it)."""
    client: str
    """Manifest slug: ``manifests/<client>.json``."""
    up_script: str
    """Repo-relative script that brings the client's stack up."""
    contract: str | None = None
    """Repo-relative QA tester contract (``agents/qa-tester.md``) for the E2E brief."""


class StackStatus(StrEnum):
    UP = "up"
    SKIPPED = "skipped"
    """No QA harness: nothing was started (the front's E2E runner may still work)."""
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class StackOutcome:
    status: StackStatus
    detail: str
    log: str | None = None
    """The harness output, relative to the evidence folder."""


def rewrite_manifest(manifest: Mapping[str, object], locals_: Mapping[str, str]) -> Json:
    """A copy of ``manifest`` with ``repos.<key>.local`` set for every ``key`` of
    ``locals_`` (``be``/``fe``).

    Raises:
        StackConfigError: the manifest has no ``repos.<key>`` object for a key.
    """
    rewritten: Json = copy.deepcopy(dict(manifest))
    repos = _object(rewritten.get("repos"))
    for key, path in locals_.items():
        entry = repos.get(key)
        if not isinstance(entry, dict):
            raise StackConfigError(f"the QA manifest has no repos.{key} entry")
        cast("Json", entry)["local"] = path
    return rewritten


def manifest_sides(manifest: Mapping[str, object]) -> tuple[str, ...]:
    """The ``repos`` keys the manifest declares (``be``, ``fe``), sorted."""
    return tuple(sorted(_object(manifest.get("repos"))))


def report_dir(manifest: Mapping[str, object]) -> str:
    """Where the harness writes (``<report_dir>/logs/<ts>/``), relative to its repo."""
    value = manifest.get("report_dir")
    return value if isinstance(value, str) else ""


def declared_ports(manifest: Mapping[str, object]) -> tuple[int, ...]:
    """Every TCP port the manifest names: ``port``/``port_free_check``/``health.port``
    fields, ports of ``health.url``s and the values of ``ports_detail`` maps."""
    return tuple(sorted(set(_ports(manifest))))


def compose_dirs(manifest: Mapping[str, object], locals_: Mapping[str, str]) -> tuple[str, ...]:
    """The expanded ``cwd`` of every ``docker-compose`` service, in manifest order."""
    dirs: list[str] = []
    for service in _list(manifest.get("services")):
        entry = _object(service)
        cwd = entry.get("cwd")
        if entry.get("kind") == "docker-compose" and isinstance(cwd, str):
            expanded = _PLACEHOLDER.sub(lambda m: locals_.get(m["side"], m[0]), cwd)
            if expanded not in dirs:
                dirs.append(expanded)
    return tuple(dirs)


def _ports(node: object) -> Iterator[int]:
    if isinstance(node, list):
        for item in cast("list[object]", node):
            yield from _ports(item)
        return
    if not isinstance(node, dict):
        return
    for key, value in cast("Json", node).items():
        if key in _PORT_KEYS:
            yield from _port(value)
        elif key == "ports_detail":
            for port in _object(value).values():
                yield from _port(port)
        elif key == "url" and isinstance(value, str):
            yield from _url_port(value)
        else:
            yield from _ports(value)


def _port(value: object) -> Iterator[int]:
    if isinstance(value, bool):
        return
    if isinstance(value, int):
        yield value
    elif isinstance(value, str) and value.isdigit():
        yield int(value)


def _url_port(url: str) -> Iterator[int]:
    try:
        port = urlsplit(url).port
    except ValueError:
        return
    if port is not None:
        yield port


def _object(value: object) -> Json:
    return cast("Json", value) if isinstance(value, dict) else {}


def _list(value: object) -> list[object]:
    return cast("list[object]", value) if isinstance(value, list) else []

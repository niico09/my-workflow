"""``herdr-init --register``: add the parent and its repos to herdr-flow's config.

The merge itself is pure (:func:`merge_registration`, add-only). This use case reads
the config, validates the merged document with herdr-flow's own :class:`FlowConfig`
rules before anything is written, and writes through a port that keeps a timestamped
backup of the previous file.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Protocol

from herdr_kit.flow.domain.config import FlowConfig
from herdr_kit.flow.domain.flow_key import slugify
from herdr_kit.workspace.domain.registration import (
    Registration,
    RepoRegistration,
    merge_registration,
    side_of,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from herdr_kit.shared.ports.clock import WallClock
    from herdr_kit.workspace.domain.classification import RepoKind


class FlowConfigDocument(Protocol):
    """The raw ``flow.json`` document on some storage."""

    @property
    def location(self) -> str: ...

    def read(self) -> object | None:
        """The parsed document, ``None`` when there is no config yet.

        Raises ``ConfigError`` when it exists but is not JSON.
        """
        ...

    def write(self, document: object, stamp: str) -> str | None:
        """Replace the document, first copying the current one to a backup named with
        ``stamp``; return the backup's location (``None`` when there was no file)."""
        ...


@dataclass(frozen=True, slots=True)
class RegisterReport:
    config: str
    changes: tuple[str, ...]
    skipped: tuple[str, ...]
    written: bool
    backup: str | None


def registration_for(
    parent_dir: str, repos: Iterable[tuple[str, tuple[RepoKind, ...]]]
) -> Registration:
    """Keys are slugs of the directory names (``Acme-be`` -> ``acme-be``); repos that are
    not development repos are left out and listed in :attr:`Registration.skipped`."""
    parent = PurePosixPath(parent_dir)
    registered: list[RepoRegistration] = []
    skipped: list[str] = []
    for name, kinds in repos:
        key, side = slugify(name), side_of(kinds)
        if side is None:
            kind = "+".join(k.value for k in kinds)
            skipped.append(f"{key}: {kind} is not a development repo")
        else:
            registered.append(RepoRegistration(key, str(parent / name), side))
    return Registration(slugify(parent.name), str(parent), tuple(registered), tuple(skipped))


class RegisterWorkspace:
    def __init__(self, config: FlowConfigDocument, clock: WallClock) -> None:
        self._config = config
        self._clock = clock

    def run(self, registration: Registration, *, dry_run: bool = False) -> RegisterReport:
        """Merge and write (unless ``dry_run`` or nothing changes).

        Raises:
            RegistrationError: the existing config has the wrong shape.
            ConfigError: the existing config is not JSON, or the merge result would not
                pass herdr-flow's validation (nothing is written then).
        """
        result = merge_registration(self._config.read(), registration)
        written, backup = False, None
        if result.changes:
            FlowConfig.from_document(result.document, self._config.location)
            if not dry_run:
                stamp = self._clock.now().strftime("%Y%m%dT%H%M%SZ")
                backup = self._config.write(result.document, stamp)
                written = True
        return RegisterReport(
            self._config.location, result.changes, result.skipped, written, backup
        )

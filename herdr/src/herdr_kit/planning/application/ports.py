"""Ports the planning use case depends on; adapters implement them."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from herdr_kit.workspace.domain.manifest import ParentManifest


class DocumentUnreadableError(Exception):
    """A parent document exists but cannot or must not be read; the message says why."""


class ParentContext(Protocol):
    """What the planner reads of a parent: the ``.herdr`` cache of ``herdr-init`` and a few
    documents of the parent itself."""

    def load_manifest(self) -> ParentManifest | None:
        """The manifest, ``None`` when the parent was never profiled.

        Raises ``ManifestFormatError`` when it exists but cannot be trusted.
        """
        ...

    def read_digest(self, digest_path: str) -> str | None:
        """A repo's context digest by its manifest path (relative to ``.herdr``),
        ``None`` when it is missing."""
        ...

    def read_document(self, name: str, max_bytes: int) -> str | None:
        """The first ``max_bytes`` of a text file directly under the parent, ``None`` when
        it is missing.

        Raises ``DocumentUnreadableError`` when it exists but the system or the file policy
        (secret, binary, outside the parent) refuses it: ignoring it would drop the owner's
        goals silently.
        """
        ...

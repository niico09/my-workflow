"""Ports the planning use case depends on; adapters implement them."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from herdr_kit.workspace.domain.manifest import ParentManifest


class ParentContext(Protocol):
    """What ``herdr-init`` cached about a parent (``<parent>/.herdr``)."""

    def load_manifest(self) -> ParentManifest | None:
        """The manifest, ``None`` when the parent was never profiled.

        Raises ``ManifestFormatError`` when it exists but cannot be trusted.
        """
        ...

    def read_digest(self, digest_path: str) -> str | None:
        """A repo's context digest by its manifest path (relative to ``.herdr``),
        ``None`` when it is missing."""
        ...

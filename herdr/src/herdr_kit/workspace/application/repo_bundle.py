"""The material a tool-less agent gets to digest a repo: a bounded, pre-filtered bundle.

Used when the active backend cannot deny paths to a read-only agent (pi): instead of
letting it explore, the use case reads the guides, ``docs/*.md``, manifests and entry
points itself (secret-like and binary files are never read) and puts them, with a tree
of the committed files, in the prompt.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.workspace.application.ports import RefusedPathError
from herdr_kit.workspace.domain.context_bundle import (
    BundleFile,
    render_bundle,
    repo_bundle_picks,
    tree_order,
)

if TYPE_CHECKING:
    from herdr_kit.workspace.application.ports import RepoFiles, RepoLocation

MAX_REPO_BUNDLE_BYTES = 48 * 1024
MAX_TREE_ENTRIES = 300


class RepoBundler:
    def __init__(
        self,
        files: RepoFiles,
        max_bytes: int = MAX_REPO_BUNDLE_BYTES,
        max_tree: int = MAX_TREE_ENTRIES,
    ) -> None:
        self._files = files
        self._max_bytes = max_bytes
        self._max_tree = max_tree

    def bundle(self, repo: RepoLocation) -> str:
        tracked = self._files.tracked_files(repo)
        heads: list[BundleFile] = []
        for pick in repo_bundle_picks(tracked):
            try:
                heads.append(
                    BundleFile(pick.path, self._files.read_text(repo, pick.path, pick.max_bytes))
                )
            except RefusedPathError:
                continue
        tree = tree_order(tracked)[: self._max_tree]
        return render_bundle(tree, heads, self._max_bytes, len(tracked))

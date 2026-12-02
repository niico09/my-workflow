"""Index each non-repo top-level folder of the parent as one entry.

Planning reads names only plus the content hashes of the few bundle files
(:func:`~herdr_kit.workspace.domain.folders.bundle_files`); building reads those files
(size-capped) only when an LLM will summarize. Other files in the folder are never
opened, hashed or sent anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from herdr_kit.shared.ports.agent_runner import AgentRunnerError
from herdr_kit.workspace.application.doc_index import Action, DocResult, entry_action
from herdr_kit.workspace.application.ports import RefusedPathError
from herdr_kit.workspace.domain.context_bundle import BundleFile, render_bundle
from herdr_kit.workspace.domain.docs import DocCategory
from herdr_kit.workspace.domain.folders import (
    MAX_FOLDER_FILES,
    bundle_files,
    describe_folder,
    folder_fingerprint,
    package_outline,
)
from herdr_kit.workspace.domain.manifest import DocEntry, SummarySource

if TYPE_CHECKING:
    from collections.abc import Mapping

    from herdr_kit.workspace.application.llm_steps import LlmSteps
    from herdr_kit.workspace.application.ports import DocSource
    from herdr_kit.workspace.domain.folders import FolderListing
    from herdr_kit.workspace.domain.manifest import ParentManifest

MAX_FOLDER_PROSE_BYTES = 4 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
"""A ``package.json`` is read whole enough to parse, but only its names are kept."""
MAX_FOLDER_BUNDLE_BYTES = 16 * 1024


@dataclass(frozen=True, slots=True)
class FolderPlan:
    listing: FolderListing
    bundle_hashes: Mapping[str, str]
    """Content hashes of the files whose content may enter the summary bundle."""
    fingerprint: str
    action: Action
    previous: DocEntry | None

    @property
    def path(self) -> str:
        return self.listing.path

    @property
    def category(self) -> DocCategory:
        return DocCategory.FOLDER

    @property
    def needs_summary(self) -> bool:
        return self.action is not Action.UNCHANGED


class FolderIndexer:
    def __init__(
        self,
        source: DocSource,
        llm: LlmSteps | None,
        parent_dir: str,
        max_files: int = MAX_FOLDER_FILES,
    ) -> None:
        self._source = source
        self._llm = llm
        self._parent_dir = parent_dir
        self._max_files = max_files

    def plan(
        self, excluded: frozenset[str], previous: ParentManifest | None, *, force: bool
    ) -> tuple[FolderPlan, ...]:
        plans: list[FolderPlan] = []
        for folder in sorted(self._source.list_folders(excluded)):
            listing = self._source.folder_listing(folder, self._max_files)
            hashes = self._bundle_hashes(listing)
            current = folder_fingerprint(listing, hashes)
            old = previous.doc(listing.path) if previous else None
            action = entry_action(old, current, force=force, llm=self._llm is not None)
            plans.append(FolderPlan(listing, hashes, current, action, old))
        return tuple(plans)

    def _bundle_hashes(self, listing: FolderListing) -> dict[str, str]:
        hashes: dict[str, str] = {}
        for path in bundle_files(listing):
            try:
                hashes[path] = self._source.content_hash(path)
            except RefusedPathError:
                continue
        return hashes

    def build(self, plan: FolderPlan) -> DocResult:
        if not plan.needs_summary and plan.previous is not None:
            return DocResult(plan.previous)
        warning = None
        if self._llm is not None:
            try:
                summary = self._llm.summarize_folder(
                    plan.path, self._bundle(plan), self._parent_dir
                )
                return DocResult(self._entry(plan, summary, SummarySource.LLM))
            except AgentRunnerError as exc:
                warning = f"{plan.path}: LLM summary failed, kept a deterministic one: {exc}"
        summary = describe_folder(plan.listing)
        return DocResult(self._entry(plan, summary, SummarySource.DETERMINISTIC), warning)

    @staticmethod
    def _entry(plan: FolderPlan, summary: str, source: SummarySource) -> DocEntry:
        return DocEntry(plan.path, DocCategory.FOLDER, summary, plan.fingerprint, source)

    def _bundle(self, plan: FolderPlan) -> str:
        files: list[BundleFile] = []
        for path in plan.bundle_hashes:
            manifest = PurePosixPath(path).name == "package.json"
            cap = MAX_MANIFEST_BYTES if manifest else MAX_FOLDER_PROSE_BYTES
            try:
                text = self._source.read_text(path, cap)
            except RefusedPathError:
                continue
            if manifest:
                outline = package_outline(text)
                if outline is None:
                    continue
                text = outline
            files.append(BundleFile(path, text))
        listing = plan.listing
        return render_bundle(listing.visible, files, MAX_FOLDER_BUNDLE_BYTES, listing.total)

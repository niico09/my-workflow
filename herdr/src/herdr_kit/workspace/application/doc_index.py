"""Index the parent's own documents: plan from hashes, summarize prose only.

Secrets and binaries are listed by path and never read; other text is hashed but never
sent to an LLM; only prose (Markdown, plain text) is read, size-capped, and summarized.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from herdr_kit.shared.ports.agent_runner import AgentRunnerError
from herdr_kit.workspace.application.ports import RefusedPathError
from herdr_kit.workspace.application.prompts import deterministic_summary
from herdr_kit.workspace.domain.docs import DocCategory, categorize
from herdr_kit.workspace.domain.file_policy import FileClass, classify_path
from herdr_kit.workspace.domain.manifest import DocEntry, SummarySource

if TYPE_CHECKING:
    from herdr_kit.workspace.application.llm_steps import LlmSteps
    from herdr_kit.workspace.application.ports import DocSource
    from herdr_kit.workspace.domain.manifest import ParentManifest

MAX_DOC_BYTES = 64 * 1024


class Action(StrEnum):
    NEW = "new"
    CHANGED = "changed"
    UNCHANGED = "unchanged"


def entry_action(
    old: DocEntry | None, content_hash: str | None, *, force: bool, llm: bool
) -> Action:
    """New without a stored entry; changed when forced, stale, or upgradable to an LLM
    summary; unchanged otherwise."""
    if old is None:
        return Action.NEW
    stale = old.content_hash != content_hash
    upgrade = llm and old.summary_source is SummarySource.DETERMINISTIC
    return Action.CHANGED if force or stale or upgrade else Action.UNCHANGED


@dataclass(frozen=True, slots=True)
class DocPlan:
    path: str
    file_class: FileClass
    category: DocCategory
    content_hash: str | None
    action: Action
    previous: DocEntry | None

    @property
    def needs_summary(self) -> bool:
        return self.file_class is FileClass.SUMMARIZABLE and self.action is not Action.UNCHANGED


@dataclass(frozen=True, slots=True)
class DocResult:
    entry: DocEntry
    warning: str | None = None


class DocIndexer:
    def __init__(
        self,
        source: DocSource,
        llm: LlmSteps | None,
        parent_dir: str,
        max_bytes: int = MAX_DOC_BYTES,
    ) -> None:
        self._source = source
        self._llm = llm
        self._parent_dir = parent_dir
        self._max_bytes = max_bytes

    def plan(
        self, excluded: frozenset[str], previous: ParentManifest | None, *, force: bool
    ) -> tuple[DocPlan, ...]:
        plans: list[DocPlan] = []
        for path in sorted(self._source.list_docs(excluded)):
            file_class = classify_path(path)
            readable = file_class in {FileClass.SUMMARIZABLE, FileClass.OTHER}
            content_hash = self._source.content_hash(path) if readable else None
            category = DocCategory.SECRET if file_class is FileClass.SECRET else categorize(path)
            old = previous.doc(path) if previous else None
            plans.append(
                DocPlan(
                    path,
                    file_class,
                    category,
                    content_hash,
                    self._action(old, content_hash, force),
                    old,
                )
            )
        return tuple(plans)

    def _action(self, old: DocEntry | None, content_hash: str | None, force: bool) -> Action:
        return entry_action(old, content_hash, force=force, llm=self._llm is not None)

    def build(self, plan: DocPlan) -> DocResult:
        if plan.file_class in {FileClass.SECRET, FileClass.BINARY}:
            return DocResult(DocEntry(plan.path, plan.category, None, None, None))
        if plan.file_class is FileClass.OTHER:
            return DocResult(DocEntry(plan.path, plan.category, None, plan.content_hash, None))
        if not plan.needs_summary and plan.previous is not None:
            return DocResult(plan.previous)
        try:
            text = self._source.read_text(plan.path, self._max_bytes)
        except RefusedPathError as exc:
            entry = DocEntry(plan.path, plan.category, None, plan.content_hash, None)
            return DocResult(entry, f"{plan.path}: not summarized: {exc}")
        warning = None
        if self._llm is not None:
            try:
                summary = self._llm.summarize(plan.path, text, self._parent_dir)
                entry = DocEntry(
                    plan.path, plan.category, summary, plan.content_hash, SummarySource.LLM
                )
                return DocResult(entry)
            except AgentRunnerError as exc:
                warning = f"{plan.path}: LLM summary failed, kept a deterministic one: {exc}"
        summary = deterministic_summary(text)
        entry = DocEntry(
            plan.path, plan.category, summary, plan.content_hash, SummarySource.DETERMINISTIC
        )
        return DocResult(entry, warning)

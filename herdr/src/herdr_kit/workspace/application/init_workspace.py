"""``herdr-init``: profile the repos under a parent directory and index its documents.

:meth:`InitWorkspace.plan` scans and compares with the stored manifest without any LLM
call or write (``--dry-run`` prints it). :meth:`InitWorkspace.apply` regenerates only
what changed: a repo when its fingerprint (head sha + signals) moved, its digest file
is missing, or its digest was deterministic and an LLM is now available; a top-level
document when its content hash moved; a non-repo folder (one entry each) when its
listing or the few prose/manifest files of its bundle changed. When the resulting
manifest equals the stored one nothing is written, so a re-run over an unchanged
parent is a no-op.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from herdr_kit.shared.ports.agent_runner import AgentPolicyUnsupported, AgentRunnerError
from herdr_kit.workspace.application.doc_index import Action, DocIndexer
from herdr_kit.workspace.application.folder_index import FolderIndexer
from herdr_kit.workspace.application.llm_steps import LlmSteps
from herdr_kit.workspace.application.prompts import deterministic_digest
from herdr_kit.workspace.application.repo_bundle import RepoBundler
from herdr_kit.workspace.domain.classification import Confidence, classify
from herdr_kit.workspace.domain.manifest import (
    DocEntry,
    ManifestFormatError,
    ParentManifest,
    RepoProfile,
    SummarySource,
)
from herdr_kit.workspace.domain.qa import detect_qa_harness
from herdr_kit.workspace.domain.stack import detect_commands, detect_stack

if TYPE_CHECKING:
    from herdr_kit.shared.ports.agent_runner import AgentRunner
    from herdr_kit.shared.ports.clock import WallClock
    from herdr_kit.workspace.application.doc_index import DocPlan
    from herdr_kit.workspace.application.folder_index import FolderPlan
    from herdr_kit.workspace.application.ports import (
        DocSource,
        GitState,
        RepoFiles,
        RepoLocation,
        RepoScanner,
        WorkspaceStore,
    )
    from herdr_kit.workspace.domain.classification import Classification
    from herdr_kit.workspace.domain.signals import RepoSignals
    from herdr_kit.workspace.domain.stack import Commands

__all__ = ["Action", "InitPlan", "InitReport", "InitWorkspace", "RepoPlan", "WorkspacePorts"]


@dataclass(frozen=True, slots=True)
class WorkspacePorts:
    """The parent directory as the use case sees it: its repos, its documents, ``.herdr``."""

    scanner: RepoScanner
    docs: DocSource
    store: WorkspaceStore
    repo_files: RepoFiles


@dataclass(frozen=True, slots=True)
class RepoPlan:
    location: RepoLocation
    signals: RepoSignals
    git: GitState
    classification: Classification
    fingerprint: str
    action: Action
    previous: RepoProfile | None


@dataclass(frozen=True, slots=True)
class InitPlan:
    parent: str
    repos: tuple[RepoPlan, ...]
    docs: tuple[DocPlan, ...]
    folders: tuple[FolderPlan, ...]
    previous: ParentManifest | None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InitReport:
    manifest: ParentManifest
    written: bool
    regenerated_repos: tuple[str, ...]
    regenerated_docs: tuple[str, ...]
    warnings: tuple[str, ...]


def fingerprint(git: GitState, signals: RepoSignals) -> str:
    return hashlib.sha256(f"{git.head_sha}\n{signals.digest()}".encode()).hexdigest()


class InitWorkspace:
    def __init__(
        self,
        parent_dir: str,
        ports: WorkspacePorts,
        clock: WallClock,
        runner: AgentRunner | None = None,
    ) -> None:
        """``runner`` ``None`` means ``--no-llm``: every text is derived deterministically."""
        self._parent_dir = parent_dir
        self._scanner = ports.scanner
        self._store = ports.store
        self._clock = clock
        self._llm = LlmSteps(runner) if runner is not None else None
        self._docs = DocIndexer(ports.docs, self._llm, parent_dir)
        self._folders = FolderIndexer(ports.docs, self._llm, parent_dir)
        self._bundler = RepoBundler(ports.repo_files)

    def run(self, *, force: bool = False) -> InitReport:
        return self.apply(self.plan(force=force))

    def plan(self, *, force: bool = False) -> InitPlan:
        warnings: tuple[str, ...] = ()
        try:
            previous = self._store.load_manifest()
        except ManifestFormatError as exc:
            previous = None
            warnings = (f"stored manifest ignored, rebuilding it: {exc}",)
        repos = tuple(self._plan_repo(loc, previous, force) for loc in self._scanner.find_repos())
        excluded = frozenset(PurePosixPath(r.location.path).parts[0] for r in repos)
        docs = self._docs.plan(excluded, previous, force=force)
        folders = self._folders.plan(excluded, previous, force=force)
        name = PurePosixPath(self._parent_dir).name
        return InitPlan(name, repos, docs, folders, previous, warnings)

    def _plan_repo(
        self, location: RepoLocation, previous: ParentManifest | None, force: bool
    ) -> RepoPlan:
        signals = self._scanner.signals(location)
        git = self._scanner.git_state(location)
        current = fingerprint(git, signals)
        old = previous.repo(location.name) if previous else None
        return RepoPlan(
            location,
            signals,
            git,
            classify(signals),
            current,
            self._repo_action(old, current, force),
            old,
        )

    def _repo_action(self, old: RepoProfile | None, current: str, force: bool) -> Action:
        if old is None:
            return Action.NEW
        stale = old.fingerprint != current or not self._store.digest_exists(old.name)
        upgrade = self._llm is not None and old.digest_source is SummarySource.DETERMINISTIC
        return Action.CHANGED if force or stale or upgrade else Action.UNCHANGED

    def apply(self, plan: InitPlan) -> InitReport:
        warnings: list[str] = list(plan.warnings)
        profiles: list[RepoProfile] = []
        regenerated: list[str] = []
        for repo in plan.repos:
            if repo.action is Action.UNCHANGED and repo.previous is not None:
                profiles.append(repo.previous)
                continue
            profiles.append(self._profile(repo, warnings))
            regenerated.append(repo.location.name)
        results = [self._docs.build(doc) for doc in plan.docs]
        results += [self._folders.build(folder) for folder in plan.folders]
        warnings += [r.warning for r in results if r.warning]
        docs: list[DocEntry] = sorted((r.entry for r in results), key=lambda e: e.path)
        manifest = ParentManifest(
            parent=plan.parent,
            generated_at=plan.previous.generated_at if plan.previous else "",
            repos=tuple(profiles),
            docs=tuple(docs),
        )
        written = manifest != plan.previous
        if written:
            manifest = replace(
                manifest, generated_at=self._clock.now().isoformat(timespec="seconds")
            )
            self._store.save_manifest(manifest)
        return InitReport(
            manifest=manifest,
            written=written,
            regenerated_repos=tuple(regenerated),
            regenerated_docs=tuple(
                sorted(d.path for d in (*plan.docs, *plan.folders) if d.needs_summary)
            ),
            warnings=tuple(warnings),
        )

    def _llm_digest(
        self, llm: LlmSteps, repo: RepoPlan, classification: Classification, commands: Commands
    ) -> str:
        """Explore read-only with secrets denied when the backend can enforce it; else (or
        when the backend changed mid-run and refuses) digest a pre-filtered bundle."""
        name = repo.location.name
        cwd = str(PurePosixPath(self._parent_dir) / repo.location.path)
        if llm.explores_safely:
            try:
                return llm.digest(name, cwd, classification, commands)
            except AgentPolicyUnsupported:
                pass
        bundle = self._bundler.bundle(repo.location)
        return llm.digest_from_bundle(name, cwd, classification, commands, bundle)

    def _profile(self, repo: RepoPlan, warnings: list[str]) -> RepoProfile:
        name = repo.location.name
        cwd = str(PurePosixPath(self._parent_dir) / repo.location.path)
        classification = repo.classification
        if self._llm is not None and classification.confidence is Confidence.LOW:
            try:
                classification = self._llm.refine(name, repo.signals, classification, cwd)
            except AgentRunnerError as exc:
                warnings.append(f"{name}: LLM classification ignored: {exc}")
        stack = detect_stack(repo.signals)
        commands = detect_commands(repo.signals)
        source = SummarySource.DETERMINISTIC
        digest = deterministic_digest(name, repo.signals, classification, stack, commands)
        if self._llm is not None:
            try:
                digest = self._llm_digest(self._llm, repo, classification, commands)
                source = SummarySource.LLM
            except AgentRunnerError as exc:
                warnings.append(f"{name}: LLM digest failed, wrote a deterministic one: {exc}")
        self._store.save_digest(name, digest)
        return RepoProfile(
            name=name,
            path=repo.location.path,
            kinds=classification.kinds,
            confidence=classification.confidence,
            evidence=classification.evidence,
            stack=stack,
            commands=commands,
            branch=repo.git.branch,
            base_branch=repo.git.base_branch,
            head_sha=repo.git.head_sha,
            fingerprint=repo.fingerprint,
            digest_path=f"context/{name}.md",
            digest_source=source,
            qa=detect_qa_harness(repo.signals),
        )

"""In-memory fakes for the workspace ports."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from herdr_kit.shared.ports.agent_runner import (
    AgentPolicyUnsupported,
    AgentRequest,
    AgentResult,
    AgentRunnerError,
    ToolPolicy,
)
from herdr_kit.workspace.application.ports import GitState, RefusedPathError, RepoLocation
from herdr_kit.workspace.domain.file_policy import FileClass, classify_path
from herdr_kit.workspace.domain.folders import FolderListing
from herdr_kit.workspace.domain.manifest import ManifestFormatError
from herdr_kit.workspace.domain.signals import Manifest, RepoSignals

if TYPE_CHECKING:
    from herdr_kit.workspace.domain.manifest import ParentManifest

SECRET_CONTENT = b"-----BEGIN PRIVATE KEY-----SECRET-CONTENT-XYZ"


@dataclass
class FakeRepo:
    signals: RepoSignals
    git: GitState = field(default_factory=lambda: GitState("sha-1", "main", "main"))
    tracked: dict[str, bytes] = field(default_factory=dict)
    """Committed files and their content (repo-relative)."""


@dataclass
class FakeScanner:
    repos: dict[str, FakeRepo] = field(default_factory=dict)

    def find_repos(self) -> list[RepoLocation]:
        return [RepoLocation(name, name) for name in sorted(self.repos)]

    def signals(self, repo: RepoLocation) -> RepoSignals:
        return self.repos[repo.name].signals

    def git_state(self, repo: RepoLocation) -> GitState:
        return self.repos[repo.name].git

    def tracked_files(self, repo: RepoLocation) -> list[str]:
        return sorted(self.repos[repo.name].tracked)

    def read_text(self, repo: RepoLocation, path: str, max_bytes: int) -> str:
        if classify_path(path) in {FileClass.SECRET, FileClass.BINARY}:
            raise RefusedPathError(f"{path}: never read")
        return self.repos[repo.name].tracked[path][:max_bytes].decode()


@dataclass
class FakeDocs:
    files: dict[str, bytes] = field(default_factory=dict)
    touched: list[str] = field(default_factory=list)
    """Every path whose content was read or hashed."""
    refused: set[str] = field(default_factory=set)

    def list_docs(self, excluded: frozenset[str]) -> list[str]:
        return sorted(p for p in self.files if "/" not in p and p not in excluded)

    def list_folders(self, excluded: frozenset[str]) -> list[str]:
        tops = {p.split("/")[0] for p in self.files if "/" in p}
        return sorted(t for t in tops if t not in excluded and not t.startswith("."))

    def folder_listing(self, folder: str, limit: int) -> FolderListing:
        inside = sorted(
            (p for p in self.files if p.startswith(f"{folder}/")),
            key=lambda p: (p.count("/"), p),
        )
        return FolderListing(folder, tuple(inside[:limit]), len(inside))

    def content_hash(self, path: str) -> str:
        self.touched.append(path)
        return hashlib.sha256(self.files[path]).hexdigest()

    def read_text(self, path: str, max_bytes: int) -> str:
        self.touched.append(path)
        if path in self.refused:
            raise RefusedPathError("binary content")
        return self.files[path][:max_bytes].decode("utf-8", errors="replace")


@dataclass
class FakeStore:
    manifest: ParentManifest | None = None
    digests: dict[str, str] = field(default_factory=dict)
    manifest_writes: int = 0
    broken: bool = False

    def load_manifest(self) -> ParentManifest | None:
        if self.broken:
            raise ManifestFormatError("unsupported schema_version 99")
        return self.manifest

    def save_manifest(self, manifest: ParentManifest) -> None:
        self.manifest = manifest
        self.manifest_writes += 1

    def digest_exists(self, name: str) -> bool:
        return name in self.digests

    def save_digest(self, name: str, text: str) -> None:
        self.digests[name] = text


@dataclass
class FakeRunner:
    """Answers by prompt kind; ``fail_for`` names cwd suffixes whose runs fail."""

    requests: list[AgentRequest] = field(default_factory=list)
    kinds_answer: str = '{"kinds": ["library"]}'
    fail_for: set[str] = field(default_factory=set)
    path_denies: bool = True
    """What the runner reports; ``False`` also makes it refuse path denies, like pi."""
    refuses_denies: bool = False
    """Refuse path denies while reporting support (a backend switched mid-run)."""

    @property
    def backend(self) -> str:
        return "fake"

    @property
    def supports_path_denies(self) -> bool:
        return self.path_denies

    def run(self, request: AgentRequest) -> AgentResult:
        restricted = request.tools is ToolPolicy.READ_ONLY and bool(request.denied_paths)
        if restricted and (self.refuses_denies or not self.path_denies):
            raise AgentPolicyUnsupported("fake: cannot deny paths")
        self.requests.append(request)
        if any(request.cwd.endswith(name) for name in self.fail_for):
            raise AgentRunnerError("fake: boom")
        if "Return only JSON" in request.prompt:
            return AgentResult(self.kinds_answer, "fake")
        if "Summarize this folder" in request.prompt:
            return AgentResult("LLM folder summary.", "fake")
        if "Summarize this document" in request.prompt:
            return AgentResult("LLM summary.", "fake")
        return AgentResult("# Digest\nLLM digest.", "fake")


class FixedClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current


def node_repo(*files: str, deps: tuple[str, ...] = (), scripts: tuple[str, ...] = ()) -> FakeRepo:
    manifest = Manifest("package.json", frozenset(deps), frozenset(scripts))
    return FakeRepo(RepoSignals(frozenset({"package.json", *files}), (manifest,)))

"""In-memory fakes for the verification ports."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.shared.ports.agent_runner import AgentRequest, AgentResult
from herdr_kit.verification.application.ports import (
    EnvFilesError,
    GitHostError,
    GitWorkspaceError,
    GuardError,
    InstalledEnv,
    MergeResult,
    PrHead,
    PrState,
    StackError,
    StackRequest,
)
from herdr_kit.verification.domain.guard import (
    FileFacts,
    GuardFinding,
    PathEntry,
    WorktreeSnapshot,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from herdr_kit.verification.domain.env import EnvFile


@dataclass
class FakeGitWorkspace:
    """Records every git operation; ``conflicts`` maps a merged ref to its conflicted
    files, ``missing`` lists branches without a ref, ``unfetchable`` branches ``origin``
    does not have, ``in_base`` commits every base already contains."""

    conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])
    missing: set[str] = field(default_factory=set[str])
    unfetchable: set[str] = field(default_factory=set[str])
    in_base: set[str] = field(default_factory=set[str])
    offline: bool = False
    ops: list[tuple[str, ...]] = field(default_factory=list[tuple[str, ...]])

    def refresh(self, checkout: str) -> None:
        self.ops.append(("refresh", checkout))
        if self.offline:
            raise GitWorkspaceError("could not resolve host")

    def start_point(self, checkout: str, base: str) -> str:
        return f"origin/{base}"

    def branch_ref(self, checkout: str, branch: str) -> str:
        if branch in self.missing:
            raise GitWorkspaceError(f"no branch {branch}")
        return branch

    def fetch_branch(self, checkout: str, branch: str) -> str:
        self.ops.append(("fetch", checkout, branch))
        if branch in self.unfetchable:
            raise GitWorkspaceError(f"couldn't find remote ref {branch}")
        return f"origin/{branch}"

    def contains(self, checkout: str, ref: str, commit: str) -> bool:
        return commit in self.in_base

    def add_worktree(self, checkout: str, path: str, start: str, branch: str | None) -> None:
        self.ops.append(("add", path, start, branch or "-"))

    def merge(self, worktree: str, ref: str) -> MergeResult:
        self.ops.append(("merge", worktree, ref))
        return MergeResult(self.conflicts.get(ref, ()))

    def abort_merge(self, worktree: str) -> None:
        self.ops.append(("abort", worktree))

    def head(self, worktree: str) -> str:
        return "c0ffee" + worktree[-4:]

    def discard(self, checkout: str, path: str, branch: str | None) -> None:
        self.ops.append(("discard", path, branch or "-"))

    def kinds(self) -> list[str]:
        return [op[0] for op in self.ops]


@dataclass
class FakeEvidence:
    """Evidence in memory: ``files`` maps a name to its text (or ``copy of <source>``);
    ``existing`` lists the sources that exist."""

    existing: set[str] = field(default_factory=set[str])
    kept: dict[str, str] = field(default_factory=dict[str, str])

    def path(self, name: str) -> str:
        return f"/evidence/{name}"

    def clear(self) -> None:
        self.kept.clear()

    def write_text(self, name: str, text: str) -> str:
        self.kept[name] = text
        return name

    def copy_file(self, source: str, name: str) -> str | None:
        if source not in self.existing:
            return None
        self.kept[name] = f"copy of {source}"
        return name

    def copy_tree(self, source: str, name: str) -> str | None:
        return self.copy_file(source, name)

    def files(self) -> tuple[str, ...]:
        return tuple(sorted(self.kept))

    def rewrite_texts(self, transform: Callable[[str], str]) -> None:
        self.kept = {name: transform(text) for name, text in self.kept.items()}

    def read_text(self, name: str) -> str | None:
        return self.kept.get(name)


@dataclass
class FakeQaStack:
    prepare_error: StackError | None = None
    start_error: StackError | None = None
    stop_notes: list[str] = field(default_factory=list[str])
    calls: list[str] = field(default_factory=list[str])
    requests: list[StackRequest] = field(default_factory=list[StackRequest])

    def prepare(self, request: StackRequest) -> None:
        self.calls.append("prepare")
        self.requests.append(request)
        if self.prepare_error is not None:
            raise self.prepare_error

    def start(self, request: StackRequest) -> None:
        self.calls.append("start")
        if self.start_error is not None:
            raise self.start_error

    def stop(self, request: StackRequest) -> list[str]:
        self.calls.append("stop")
        return list(self.stop_notes)

    def logs_dir(self, request: StackRequest) -> str:
        return f"{request.harness_dir}/reports/logs"


@dataclass
class FakeE2eExecutor:
    """Answers with ``exit_code`` (or raises ``error``); records each run."""

    exit_code: int = 0
    error: Exception | None = None
    command_error: Exception | None = None
    """Raised by :meth:`command` (a front that cannot run the E2E)."""
    runs: list[tuple[str, str, str, float]] = field(default_factory=list)

    def run(
        self, worktree: str, test_file: str, output_dir: str, *, timeout_s: float, log_file: str
    ) -> int:
        self.runs.append((worktree, test_file, output_dir, timeout_s))
        if self.error is not None:
            raise self.error
        return self.exit_code

    def command(self, worktree: str, test_file: str, output_dir: str) -> str:
        if self.command_error is not None:
            raise self.command_error
        return f"npm run test:e2e -- {test_file} --output {output_dir}"


@dataclass
class FakeDependencies:
    error: Exception | None = None
    installed: list[str] = field(default_factory=list[str])

    def install(self, worktree: str, log_file: str) -> None:
        self.installed.append(worktree)
        if self.error is not None:
            raise self.error


@dataclass
class FakeGitHost:
    """``heads`` maps a PR url to what ``gh pr view`` would say; any other url gets
    ``fallback``, or fails without one. ``error`` makes every comment fail."""

    error: Exception | None = None
    heads: dict[str, PrHead] = field(default_factory=dict[str, PrHead])
    fallback: PrHead | None = None
    comments: list[tuple[str, str]] = field(default_factory=list)
    viewed: list[str] = field(default_factory=list[str])

    def pr_head(self, pr_url: str) -> PrHead:
        self.viewed.append(pr_url)
        head = self.heads.get(pr_url, self.fallback)
        if head is None:
            raise GitHostError(f"no pull request found for {pr_url}")
        return head

    def comment(self, pr_url: str, body: str) -> None:
        if self.error is not None:
            raise self.error
        self.comments.append((pr_url, body))


@dataclass
class E2eWritingAgent:
    """An E2E executor agent that writes every ``tests/*.e2e.ts`` its prompt names into
    its working directory (a real folder), like pi would, and reports ``answer``."""

    answer: str = "wrote and ran the test: 1 passed"
    requests: list[AgentRequest] = field(default_factory=list[AgentRequest])

    @property
    def backend(self) -> str:
        return "pi"

    @property
    def supports_path_denies(self) -> bool:
        return False

    def run(self, request: AgentRequest) -> AgentResult:
        self.requests.append(request)
        for name in sorted(set(re.findall(r"tests/[a-z0-9-]+\.e2e\.ts", request.prompt))):
            target = Path(request.cwd) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("import { test } from 'e2e';\n", encoding="utf-8")
        return AgentResult(self.answer, "pi")


@dataclass
class FakeEnvFiles:
    """Env files in memory: ``present`` says whether they are installed right now;
    ``timeline`` (shared with other fakes) records ``env+`` and ``env-``."""

    secrets: frozenset[str] = frozenset()
    error: EnvFilesError | None = None
    present: bool = False
    timeline: list[str] = field(default_factory=list[str])
    installs: list[tuple[str, ...]] = field(default_factory=list[tuple[str, ...]])

    def install(self, files: Sequence[EnvFile]) -> InstalledEnv:
        self.timeline.append("env+")
        if self.error is not None:
            raise self.error
        self.present = True
        self.installs.append(tuple(f.path for f in files))
        return InstalledEnv(tuple(files))

    def remove(self, installed: InstalledEnv) -> list[str]:
        self.timeline.append("env-")
        self.present = False
        return []

    def secret_values(self, installed: InstalledEnv) -> frozenset[str]:
        return self.secrets


SOUND_TEST = FileFacts(symlink=False, regular=True, size=120, executable=False)
GUARD_HEAD = "c0ffee" * 6


@dataclass
class FakeInspector:
    """A worktree the guard inspects: every agent step leaves ``changed`` behind. The
    guard snapshots twice per step (before, after): odd calls see a clean worktree,
    even ones see ``changed``. ``calls`` records ``snapshot`` and ``restore``."""

    changed: tuple[PathEntry, ...] = ()
    test: FileFacts | None = SOUND_TEST
    error: GuardError | None = None
    restore_error: GuardError | None = None
    calls: list[str] = field(default_factory=list[str])

    def snapshot(self, worktree: str, test_file: str) -> WorktreeSnapshot:
        self.calls.append("snapshot")
        if self.error is not None:
            raise self.error
        after = self.calls.count("snapshot") % 2 == 0
        return WorktreeSnapshot(GUARD_HEAD, self.changed if after else (), self.test)

    def restore(self, worktree: str, snapshot: WorktreeSnapshot) -> None:
        self.calls.append("restore")
        if self.restore_error is not None:
            raise self.restore_error


@dataclass
class FakeAnalyzer:
    """Static analysis answering ``findings`` (or raising ``error``) for each round in
    turn; the last answer repeats."""

    findings: list[tuple[GuardFinding, ...]] = field(default_factory=list[tuple[GuardFinding, ...]])
    error: GuardError | None = None
    analyzed: list[str] = field(default_factory=list[str])

    def analyze(self, worktree: str, test_file: str) -> tuple[GuardFinding, ...]:
        self.analyzed.append(test_file)
        if self.error is not None:
            raise self.error
        if not self.findings:
            return ()
        return self.findings.pop(0) if len(self.findings) > 1 else self.findings[0]


FAKE_OID = "0" * 40


def open_pr(
    head: str, base: str = "main", state: PrState = PrState.OPEN, oid: str = FAKE_OID
) -> PrHead:
    return PrHead(head, base, state, oid)

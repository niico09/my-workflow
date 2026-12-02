"""The guard over what the sandboxed E2E agent leaves in the front's integration worktree.

The agent's test later runs on the host, unsandboxed, with the allowlisted env files
present. So after every agent step (draft and repair), before any env file is
installed and before anything runs, herdr-orq checks on the host:

- **scope** (:func:`scope_findings`): the agent changed nothing but
  ``tests/<run slug>.e2e.ts``, a small, plain, regular file;
- **content** (the static analyzer port): the test imports and touches only what an
  E2E test needs.

Any finding rejects the test: the worktree is restored to the integration commit and
the verification fails without running it. This is defense in depth on top of the
sandbox, **not a sandbox**: a determined test can hide behavior from a static check
(the README lists the known bypass classes).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

MAX_TEST_BYTES = 64 * 1024
"""The largest test file the guard accepts (an E2E test is a few KiB)."""
DRAFT, REPAIR = "draft", "repair"
"""The agent steps a guard check follows."""


class ChangeKind(StrEnum):
    MODIFIED = "modified"
    ADDED = "added"
    DELETED = "deleted"
    RENAMED = "renamed"
    COPIED = "copied"
    TYPE_CHANGED = "type changed"
    UNMERGED = "unmerged"
    UNTRACKED = "untracked"
    IGNORED = "ignored"


ALLOWED_TEST_KINDS = frozenset({ChangeKind.MODIFIED, ChangeKind.UNTRACKED})
"""How the expected test file may differ: written anew or edited. The agent has no git,
so a staged, deleted or ignored test file is not the agent writing a test."""


@dataclass(frozen=True, slots=True)
class PathEntry:
    """One path git does not see as clean, fingerprinted as it is now."""

    path: str
    kind: ChangeKind
    digest: str
    """sha256 of the content (of the link target for a symlink); empty when gone."""


@dataclass(frozen=True, slots=True)
class FileFacts:
    """What ``lstat`` says of the expected test file (links are never followed)."""

    symlink: bool
    regular: bool
    size: int
    executable: bool


@dataclass(frozen=True, slots=True)
class WorktreeSnapshot:
    """The worktree at one moment: its commit, every non-clean path and the test file."""

    head: str
    entries: tuple[PathEntry, ...]
    test: FileFacts | None
    """``None`` when the expected test file does not exist."""


@dataclass(frozen=True, slots=True)
class GuardFinding:
    rule: str
    file: str
    line: int | None = None
    snippet: str = ""
    """What triggered the rule (written by the agent: the report redacts and shortens it)."""


class GuardVerdict(StrEnum):
    PASSED = "passed"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class GuardOutcome:
    """One guard check, after the ``round`` (:data:`DRAFT` or :data:`REPAIR`) agent step."""

    round: str
    findings: tuple[GuardFinding, ...] = ()
    notes: tuple[str, ...] = ()
    """What happened to the worktree after a rejection (restored, or why not)."""

    @property
    def verdict(self) -> GuardVerdict:
        return GuardVerdict.REJECTED if self.findings else GuardVerdict.PASSED

    @property
    def passed(self) -> bool:
        return self.verdict is GuardVerdict.PASSED


def changed_entries(before: WorktreeSnapshot, after: WorktreeSnapshot) -> tuple[PathEntry, ...]:
    """What differs from ``before``: new or re-fingerprinted entries, and entries that
    are gone (as :attr:`ChangeKind.DELETED`), sorted by path."""
    old = {e.path: e for e in before.entries}
    new = {e.path: e for e in after.entries}
    changed = [e for path, e in new.items() if old.get(path) != e]
    changed += [PathEntry(path, ChangeKind.DELETED, "") for path in old if path not in new]
    return tuple(sorted(changed, key=lambda e: e.path))


def scope_findings(
    before: WorktreeSnapshot,
    after: WorktreeSnapshot,
    test_file: str,
    *,
    max_bytes: int = MAX_TEST_BYTES,
) -> tuple[GuardFinding, ...]:
    """Every change of the agent step but writing ``test_file``, and every problem with
    the file itself. Empty means the scope is respected."""
    findings: list[GuardFinding] = []
    if after.head != before.head:
        moved = f"{before.head[:12]} -> {after.head[:12]}"
        findings.append(GuardFinding("head-moved", ".", snippet=moved))
    for entry in changed_entries(before, after):
        if entry.path == test_file and entry.kind in ALLOWED_TEST_KINDS:
            continue
        findings.append(GuardFinding("out-of-scope-change", entry.path, snippet=entry.kind.value))
    findings += _test_file_findings(after.test, test_file, max_bytes)
    return tuple(findings)


def analyzable(snapshot: WorktreeSnapshot, *, max_bytes: int = MAX_TEST_BYTES) -> bool:
    """Whether the test file exists and is sound enough to be read and parsed."""
    return snapshot.test is not None and not _test_file_findings(snapshot.test, "", max_bytes)


def _test_file_findings(
    facts: FileFacts | None, test_file: str, max_bytes: int
) -> tuple[GuardFinding, ...]:
    if facts is None:
        return ()
    if facts.symlink:
        return (GuardFinding("test-symlink", test_file),)
    if not facts.regular:
        return (GuardFinding("test-not-regular", test_file),)
    found: list[GuardFinding] = []
    if facts.size > max_bytes:
        found.append(GuardFinding("test-too-large", test_file, snippet=f"{facts.size} bytes"))
    if facts.executable:
        found.append(GuardFinding("test-executable", test_file))
    return tuple(found)

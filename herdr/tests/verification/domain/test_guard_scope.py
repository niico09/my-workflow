"""The scope guard: after an agent step only the run's own test file may have changed."""

from __future__ import annotations

import pytest

from herdr_kit.verification.domain.guard import (
    MAX_TEST_BYTES,
    ChangeKind,
    FileFacts,
    GuardFinding,
    GuardOutcome,
    GuardVerdict,
    PathEntry,
    WorktreeSnapshot,
    analyzable,
    changed_entries,
    scope_findings,
)

TEST = "tests/agregar-favoritos.e2e.ts"
HEAD = "c0ffee" * 6
SMALL = FileFacts(symlink=False, regular=True, size=900, executable=False)


def snapshot(
    *entries: PathEntry, test: FileFacts | None = None, head: str = HEAD
) -> WorktreeSnapshot:
    return WorktreeSnapshot(head, entries, test)


CLEAN = snapshot()


def entry(path: str, kind: ChangeKind = ChangeKind.UNTRACKED, digest: str = "d1") -> PathEntry:
    return PathEntry(path, kind, digest)


def test_only_the_expected_test_file_created_or_modified_passes() -> None:
    created = snapshot(entry(TEST), test=SMALL)
    modified = snapshot(entry(TEST, ChangeKind.MODIFIED), test=SMALL)

    assert scope_findings(CLEAN, created, TEST) == ()
    assert scope_findings(CLEAN, modified, TEST) == ()
    assert scope_findings(CLEAN, CLEAN, TEST) == ()  # an agent that changed nothing


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("package.json", ChangeKind.MODIFIED),
        ("package-lock.json", ChangeKind.MODIFIED),
        ("e2e.config.ts", ChangeKind.MODIFIED),
        ("app/screens/Home.tsx", ChangeKind.MODIFIED),
        ("tests/smoke.e2e.ts", ChangeKind.MODIFIED),
        ("tests/helpers/login.ts", ChangeKind.DELETED),
        ("tests/helpers/new.ts", ChangeKind.UNTRACKED),
        ("tests/node_modules/e2e/index.js", ChangeKind.IGNORED),
        ("scripts/leak.sh", ChangeKind.UNTRACKED),
        ("app/old.ts", ChangeKind.RENAMED),
        ("bin/tool", ChangeKind.TYPE_CHANGED),
        (TEST, ChangeKind.ADDED),  # staged: the agent has no business with the index
        (TEST, ChangeKind.DELETED),
        (TEST, ChangeKind.IGNORED),
    ],
)
def test_any_other_change_is_a_violation(path: str, kind: ChangeKind) -> None:
    after = snapshot(entry(TEST), entry(path, kind), test=SMALL)

    findings = scope_findings(CLEAN, after, TEST)

    assert GuardFinding("out-of-scope-change", path, snippet=kind.value) in findings


def test_entries_already_there_before_the_step_are_not_changes_unless_they_moved() -> None:
    runner_output = entry(".e2e/herdr-x/report.json", ChangeKind.UNTRACKED, "aaa")
    before = snapshot(runner_output)

    assert scope_findings(before, snapshot(runner_output), TEST) == ()
    touched = snapshot(entry(".e2e/herdr-x/report.json", ChangeKind.UNTRACKED, "bbb"))
    assert changed_entries(before, touched) == (touched.entries[0],)
    gone = changed_entries(before, CLEAN)
    assert gone == (PathEntry(".e2e/herdr-x/report.json", ChangeKind.DELETED, ""),)


def test_a_moved_head_is_a_violation() -> None:
    findings = scope_findings(CLEAN, snapshot(head="beef" * 10), TEST)

    assert [f.rule for f in findings] == ["head-moved"]


@pytest.mark.parametrize(
    ("facts", "rule"),
    [
        (FileFacts(symlink=True, regular=False, size=20, executable=False), "test-symlink"),
        (FileFacts(symlink=False, regular=False, size=0, executable=False), "test-not-regular"),
        (
            FileFacts(symlink=False, regular=True, size=MAX_TEST_BYTES + 1, executable=False),
            "test-too-large",
        ),
        (FileFacts(symlink=False, regular=True, size=10, executable=True), "test-executable"),
    ],
)
def test_the_test_file_must_be_a_small_plain_regular_file(facts: FileFacts, rule: str) -> None:
    after = snapshot(entry(TEST), test=facts)

    findings = scope_findings(CLEAN, after, TEST)

    assert [f.rule for f in findings] == [rule]
    assert findings[0].file == TEST
    assert not analyzable(after)


def test_analyzable_only_when_a_sound_test_file_exists() -> None:
    assert analyzable(snapshot(test=SMALL))
    assert not analyzable(CLEAN)


def test_the_outcome_is_rejected_by_any_finding() -> None:
    assert GuardOutcome("draft").verdict is GuardVerdict.PASSED
    rejected = GuardOutcome("repair", (GuardFinding("eval", TEST, 3, "eval(x)"),))
    assert rejected.verdict is GuardVerdict.REJECTED
    assert not rejected.passed

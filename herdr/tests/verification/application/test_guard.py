"""GuardE2eTest: scope then content after an agent step; any finding or guard failure
rejects the test and restores the worktree (fail closed)."""

from __future__ import annotations

from support.verification_fakes import FakeAnalyzer, FakeInspector

from herdr_kit.verification.application.guard import GuardE2eTest
from herdr_kit.verification.application.ports import GuardError
from herdr_kit.verification.domain.guard import (
    DRAFT,
    REPAIR,
    ChangeKind,
    FileFacts,
    GuardFinding,
    GuardVerdict,
    PathEntry,
)

FRONT = "/p/.herdr/runs/r1/integ/acme-fe"
TEST = "tests/agregar-favoritos.e2e.ts"
WROTE_TEST = (PathEntry(TEST, ChangeKind.UNTRACKED, "d1"),)


def step(
    inspector: FakeInspector, analyzer: FakeAnalyzer, round_: str = DRAFT
) -> tuple[GuardVerdict, tuple[GuardFinding, ...], tuple[str, ...]]:
    guard = GuardE2eTest(inspector, analyzer)
    before = guard.before(FRONT, TEST)
    outcome = guard.check(FRONT, TEST, before, round_=round_)
    assert outcome.round == round_
    return outcome.verdict, outcome.findings, outcome.notes


def test_a_test_in_scope_with_clean_content_passes_and_nothing_is_restored() -> None:
    inspector, analyzer = FakeInspector(WROTE_TEST), FakeAnalyzer()

    verdict, findings, notes = step(inspector, analyzer)

    assert verdict is GuardVerdict.PASSED
    assert findings == notes == ()
    assert analyzer.analyzed == [TEST]
    assert "restore" not in inspector.calls


def test_scope_and_content_findings_both_reject_and_the_worktree_is_restored() -> None:
    touched = (*WROTE_TEST, PathEntry("package.json", ChangeKind.MODIFIED, "d2"))
    inspector = FakeInspector(touched)
    analyzer = FakeAnalyzer([(GuardFinding("banned-global", TEST, 4, "process.env.X"),)])

    verdict, findings, notes = step(inspector, analyzer, REPAIR)

    assert verdict is GuardVerdict.REJECTED
    assert [(f.rule, f.file) for f in findings] == [
        ("out-of-scope-change", "package.json"),
        ("banned-global", TEST),
    ]
    assert inspector.calls[-1] == "restore"
    assert notes == ("worktree restored to the integration commit",)


def test_an_unsound_test_file_is_not_parsed() -> None:
    link = FileFacts(symlink=True, regular=False, size=12, executable=False)
    inspector, analyzer = FakeInspector(WROTE_TEST, test=link), FakeAnalyzer()

    verdict, findings, _ = step(inspector, analyzer)

    assert verdict is GuardVerdict.REJECTED
    assert [f.rule for f in findings] == ["test-symlink"]
    assert analyzer.analyzed == []


def test_no_test_file_is_nothing_to_parse_and_not_a_violation() -> None:
    inspector, analyzer = FakeInspector(test=None), FakeAnalyzer()

    verdict, _, _ = step(inspector, analyzer)

    assert verdict is GuardVerdict.PASSED
    assert analyzer.analyzed == []


def test_an_analyzer_failure_rejects_fail_closed() -> None:
    inspector = FakeInspector(WROTE_TEST)
    analyzer = FakeAnalyzer(error=GuardError("typescript cannot be loaded"))

    verdict, findings, _ = step(inspector, analyzer)

    assert verdict is GuardVerdict.REJECTED
    assert findings == (GuardFinding("guard-error", TEST, snippet="typescript cannot be loaded"),)
    assert inspector.calls[-1] == "restore"


def test_a_failed_restore_is_noted_and_still_rejects() -> None:
    inspector = FakeInspector(WROTE_TEST, restore_error=GuardError("not an integration worktree"))
    analyzer = FakeAnalyzer([(GuardFinding("eval", TEST, 2, "eval(x)"),)])

    verdict, _, notes = step(inspector, analyzer)

    assert verdict is GuardVerdict.REJECTED
    assert notes == ("the worktree could not be restored: not an integration worktree",)


def test_an_inspection_failure_after_the_step_rejects() -> None:
    inspector, analyzer = FakeInspector(WROTE_TEST), FakeAnalyzer()
    guard = GuardE2eTest(inspector, analyzer)
    before = guard.before(FRONT, TEST)
    inspector.error = GuardError("git status failed")

    outcome = guard.check(FRONT, TEST, before, round_=DRAFT)

    assert [f.rule for f in outcome.findings] == ["guard-error"]

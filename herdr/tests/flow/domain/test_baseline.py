"""A failure is pre-existing only when the base fails in the same way."""

from __future__ import annotations

import pytest

from herdr_kit.flow.domain.baseline import baseline_enabled, moves_dependencies, same_failure
from herdr_kit.flow.domain.checks_gate import CheckRunResult, PreReviewCheck
from herdr_kit.flow.domain.errors import ConfigError

CHECK = PreReviewCheck("tests", ("npm", "test"))


def failed(output: str, code: int | None = 1, *, timed_out: bool = False) -> CheckRunResult:
    return CheckRunResult(CHECK, code, output, timed_out=timed_out)


@pytest.mark.parametrize(
    ("candidate", "base"),
    [
        (failed("sh: eslint: not found", 127), failed("sh: eslint: not found", 127)),
        (failed("\x1b[31mFAIL\x1b[0m a.test 1.2s\n"), failed("FAIL a.test 0.9s")),
        (failed("src/a.ts:12:5 error unused"), failed("src/a.ts:10:5 error unused")),
        (failed("FAIL b\nFAIL a"), failed("FAIL a\nFAIL b")),
        (
            failed("test new ... ok\ntest old ... FAILED\n9 passed; 1 failed"),
            failed("test old ... FAILED\n8 passed; 1 failed"),
        ),
        (failed("FAIL a"), failed("FAIL a\nFAIL fixed-by-this-diff")),
        (failed("", None, timed_out=True), failed("", None, timed_out=True)),
        (failed("FAIL a", None, timed_out=True), failed("FAIL a", None, timed_out=True)),
        (failed("[Errno 2] No such file: 'cd'", None), failed("sh: cd: not found", 127)),
        (failed("Tests 4 failed | 1505 passed (1509)"), failed("Tests 4 failed | 9 passed (13)")),
        (failed("a_test.go:12: got 1"), failed("a_test.go:9: got 1")),
        (failed("src/a.ts(12,5): error TS1"), failed("src/a.ts(9,5): error TS1")),
        (failed("1 failed, 9 passed in 1.31s"), failed("1 failed, 8 passed in 0.9s")),
        (
            failed("Checking app v0.1.0 (/x)\nerror: old"),
            failed("error: old"),
        ),
    ],
)
def test_the_same_failure_on_the_base_is_pre_existing(
    candidate: CheckRunResult, base: CheckRunResult
) -> None:
    assert same_failure(candidate, base)


@pytest.mark.parametrize(
    ("candidate", "base"),
    [
        (failed("FAIL a"), failed("ok", 0)),
        (failed("FAIL a\nFAIL new"), failed("FAIL a")),
        (failed("E501 line too long"), failed("sh: eslint: not found", 127)),
        (failed("a.ts\n1:1 error unused\n9:1 error unused"), failed("a.ts\n1:1 error unused")),
        (failed("5 failed, 90 passed"), failed("4 failed, 90 passed")),
        (failed("Failures: 5"), failed("Failures: 4")),
        (failed("x", None, timed_out=True), failed("x")),
        (
            failed("FAIL new", None, timed_out=True),
            failed("Jest did not exit", None, timed_out=True),
        ),
        (failed("[Errno 13] Permission denied", None), failed("sh: x: not found", 127)),
        (failed("3 tests failed"), failed("2 tests failed")),
        (failed("failed:3"), failed("failed:2")),
        (failed("12 warnings"), failed("11 warnings")),
        (failed("issues found in 5 files"), failed("issues found in 4 files")),
        (failed("FAILED test_status[500]"), failed("FAILED test_status[404]")),
        (failed("--- FAIL: TestV2 (0.00s)"), failed("--- FAIL: TestV1 (0.00s)")),
        (failed("Checking types: 5 errors in new.ts"), failed("Checking types: 1 error in old.ts")),
        (failed("x"), failed("x", None, timed_out=True)),
        (failed("failed to start command: cd", None), failed("no bwrap", None)),
        (failed(""), failed("")),
    ],
)
def test_a_new_or_unclear_failure_belongs_to_the_diff(
    candidate: CheckRunResult, base: CheckRunResult
) -> None:
    assert not same_failure(candidate, base)


@pytest.mark.parametrize(
    ("defaults", "entry", "expected"),
    [
        ({}, {}, False),
        ({"precheck_baseline": True}, {}, True),
        ({"precheck_baseline": True}, {"precheck_baseline": False}, False),
        ({}, {"precheck_baseline": True}, True),
    ],
)
def test_the_baseline_is_opt_in_and_a_repo_overrides_the_default(
    defaults: dict[str, object], entry: dict[str, object], expected: bool
) -> None:
    assert baseline_enabled(defaults, entry) is expected


def test_a_setting_that_is_not_a_boolean_is_refused() -> None:
    with pytest.raises(ConfigError, match="precheck_baseline"):
        baseline_enabled({"precheck_baseline": "yes"}, {})


@pytest.mark.parametrize(
    "path",
    ["package.json", "web/pnpm-lock.yaml", "requirements-dev.txt", "api/uv.lock", ".gitmodules"],
)
def test_a_diff_that_moves_dependencies_cannot_be_compared(path: str) -> None:
    assert moves_dependencies(["src/a.ts", path])


def test_other_files_leave_the_installed_dependencies_alone() -> None:
    assert not moves_dependencies(["src/package.ts", "docs/requirements.md", "tsconfig.json"])

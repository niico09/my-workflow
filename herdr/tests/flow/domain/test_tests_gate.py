"""A green gate needs tests that ran: 0 tests, N-1 and N, and what a change touches."""

from __future__ import annotations

import pytest

from herdr_kit.flow.domain.tests_gate import (
    UNTESTED_WARNING,
    Change,
    classify,
    executed_count,
    judge_tests,
    untested_warning,
)

CODE = Change(code=True, tests=False)
CODE_AND_TESTS = Change(code=True, tests=True)
DOCS = Change(code=False, tests=False)


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("1392 passed, 2 skipped, 1 deselected in 23.78s", 1392),
        ("=========== 3 failed, 5 passed, 1 warning in 1.20s ===========", 8),
        ("2 xfailed, 3 passed in 0.5s", 5),
        ("4 passed, 1 skipped in 0.5s (0:00:00)", 4),
        ("no tests ran in 0.01s", 0),
        ("============ no tests ran in 0.02s ============", 0),
        ("1 error in 0.10s", 0),
        ("Tests:       1 failed, 4 passed, 5 total", 5),
        ("      Tests  4 passed | 1 failed (5)", 5),
        ("Tests: 0 total", 0),
        ("No tests found, exiting with code 1", 0),
        ("collected 3 items\n\n3 passed in 0.1s\n", 3),
        ("PASSED everything, trust me", None),
        ("", None),
    ],
)
def test_executed_count_reads_the_runners_summary(output: str, expected: int | None) -> None:
    assert executed_count(output) == expected


def test_the_last_summary_wins() -> None:
    assert executed_count("5 passed in 1s\nrerun\n7 passed in 2s\nlogs after") == 7


def test_zero_tests_fail_even_when_the_runner_exits_green() -> None:
    outcome = judge_tests(CODE, executed_count("no tests ran in 0.01s"), baseline=None)
    assert (outcome.result, outcome.ok) == ("fail", False)
    assert "0 tests" in outcome.reason


def test_n_tests_pass_and_n_minus_one_fails_against_the_base() -> None:
    assert judge_tests(CODE, executed_count("12 passed in 1s"), baseline=12).result == "ok"
    assert judge_tests(CODE, executed_count("13 passed in 1s"), baseline=12).result == "ok"
    fewer = judge_tests(CODE, executed_count("11 passed in 1s"), baseline=12)
    assert fewer.result == "fail"
    assert "11" in fewer.reason
    assert "12" in fewer.reason


def test_without_a_known_base_only_more_than_zero_is_demanded() -> None:
    assert judge_tests(CODE, 1, baseline=None).result == "ok"


def test_no_readable_output_fails_closed() -> None:
    assert judge_tests(CODE, None, baseline=None).result == "fail"


def test_a_change_that_only_touches_docs_or_config_is_waived() -> None:
    assert judge_tests(DOCS, None, baseline=50).result == "waived"
    assert judge_tests(DOCS, 0, baseline=50).ok


def test_a_change_that_only_touches_tests_still_needs_the_run() -> None:
    assert judge_tests(Change(code=False, tests=True), 0, baseline=None).result == "fail"


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["README.md", "docs/guide.rst", "pyproject.toml", ".github/workflows/ci.yml"], DOCS),
        (["package.json", "uv.lock", ".gitignore", "assets/logo.png", "LICENSE"], DOCS),
        (["src/app.py"], CODE),
        (["src/app.py", "README.md"], CODE),
        (["tests/test_app.py"], Change(code=False, tests=True)),
        (["src/app.test.ts", "src/__tests__/a.ts", "pkg/foo_test.py"], Change(False, True)),
        (["src/app.py", "tests/test_app.py"], CODE_AND_TESTS),
        (["src/app.tsx", "src/app.spec.tsx"], CODE_AND_TESTS),
        ([], DOCS),
    ],
)
def test_classify_reads_only_the_paths(paths: list[str], expected: Change) -> None:
    assert classify(paths) == expected


def test_the_warning_is_for_code_without_tests_and_silent_otherwise() -> None:
    assert untested_warning(CODE) == UNTESTED_WARNING
    assert untested_warning(CODE_AND_TESTS) is None
    assert untested_warning(DOCS) is None
    assert untested_warning(Change(code=False, tests=True)) is None

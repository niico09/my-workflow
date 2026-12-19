"""Deterministic pre-review checks: parsing, judging and finding rendering."""

from __future__ import annotations

from typing import Any

import pytest

from herdr_kit.flow.domain.checks_gate import (
    CheckKind,
    CheckMode,
    CheckRunResult,
    PreReviewCheck,
    evaluate_prechecks,
    format_precheck_finding,
    parse_pre_review_checks,
)
from herdr_kit.flow.domain.errors import ConfigError
from herdr_kit.flow.domain.tests_gate import Change

CODE = Change(code=True, tests=False)
DOCS = Change(code=False, tests=False)


def test_absent_key_returns_empty_tuple() -> None:
    assert parse_pre_review_checks({"worker": "demo-dev"}) == ()


def test_parses_defaults_and_overrides() -> None:
    checks = parse_pre_review_checks(
        {
            "pre_review_checks": [
                {"name": "lint", "cmd": ["ruff", "check", "."]},
                {"name": "tests", "cmd": "pytest -q", "timeout_s": 12.5, "mode": "warn"},
                {
                    "name": "types",
                    "cmd": "pyright",
                    "kind": "tests",
                    "mode": "required",
                    "timeout_s": 30,
                },
            ]
        }
    )

    assert checks == (
        PreReviewCheck(name="lint", cmd=("ruff", "check", ".")),
        PreReviewCheck(
            name="tests",
            cmd=("pytest", "-q"),
            timeout_s=12.5,
            mode="warn",
            kind="tests",
        ),
        PreReviewCheck(
            name="types",
            cmd=("pyright",),
            timeout_s=30.0,
            mode="required",
            kind="tests",
        ),
    )


INVALID_ENTRIES: list[dict[str, Any]] = [
    {"pre_review_checks": "ruff check ."},
    {"pre_review_checks": {}},
    {"pre_review_checks": ["lint"]},
    {"pre_review_checks": [{"cmd": ["true"]}]},
    {"pre_review_checks": [{"name": " ", "cmd": ["true"]}]},
    {"pre_review_checks": [{"name": "lint"}]},
    {"pre_review_checks": [{"name": "lint", "cmd": []}]},
    {"pre_review_checks": [{"name": "lint", "cmd": [1]}]},
    {"pre_review_checks": [{"name": "lint", "cmd": "ruff 'unclosed"}]},
    {"pre_review_checks": [{"name": "lint", "cmd": "   "}]},
    {"pre_review_checks": [{"name": "lint", "cmd": "true", "timeout_s": 0}]},
    {"pre_review_checks": [{"name": "lint", "cmd": "true", "timeout_s": -1}]},
    {"pre_review_checks": [{"name": "lint", "cmd": "true", "timeout_s": True}]},
    {"pre_review_checks": [{"name": "lint", "cmd": "true", "timeout_s": "5"}]},
    {"pre_review_checks": [{"name": "lint", "cmd": "true", "mode": "quiet"}]},
    {"pre_review_checks": [{"name": "lint", "cmd": "true", "kind": "unit"}]},
]


@pytest.mark.parametrize("entry", INVALID_ENTRIES)
def test_invalid_entries_raise_config_error(entry: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        parse_pre_review_checks(entry)


def check(
    name: str = "lint", *, mode: CheckMode = "required", kind: CheckKind = "generic"
) -> PreReviewCheck:
    return PreReviewCheck(name=name, cmd=("cmd",), mode=mode, kind=kind)


def test_a_passing_check_passes() -> None:
    outcome = evaluate_prechecks([CheckRunResult(check(), 0, "ok\n")])

    assert outcome.passed
    assert outcome.blocking_failures == ()
    assert outcome.warnings == ()
    assert len(outcome.results) == 1


def test_required_failure_blocks_and_warn_failure_only_warns() -> None:
    required = CheckRunResult(check("lint", mode="required"), 1, "lint error\n")
    warning = CheckRunResult(check("format", mode="warn"), 2, "format error\n")
    passing = CheckRunResult(check("types"), 0, "fine\n")

    outcome = evaluate_prechecks([required, warning, passing])

    assert not outcome.passed
    assert outcome.blocking_failures == (required,)
    assert outcome.warnings == (warning,)
    assert outcome.results == (required, warning, passing)


def test_warn_failure_alone_still_passes() -> None:
    warning = CheckRunResult(check("format", mode="warn"), 1, "format error\n")

    outcome = evaluate_prechecks([warning])

    assert outcome.passed
    assert outcome.blocking_failures == ()
    assert outcome.warnings == (warning,)


def test_a_timeout_fails_a_required_check_even_with_no_exit_code() -> None:
    timed_out = CheckRunResult(check(), None, "partial\n", timed_out=True)

    outcome = evaluate_prechecks([timed_out])

    assert not outcome.passed
    assert outcome.blocking_failures == (timed_out,)


def test_a_missing_exit_code_is_a_failure() -> None:
    outcome = evaluate_prechecks([CheckRunResult(check(), None, "could not start\n")])

    assert not outcome.passed


def test_tests_kind_passes_only_with_enough_executed_tests() -> None:
    tests = check("tests", kind="tests")
    passing = CheckRunResult(tests, 0, "12 passed in 1s\n", executed_tests=12)
    too_few = CheckRunResult(tests, 0, "11 passed in 1s\n", executed_tests=11)
    zero = CheckRunResult(tests, 0, "no tests ran in 0.1s\n", executed_tests=0)
    unreadable = CheckRunResult(tests, 0, "all green\n", executed_tests=None)

    assert evaluate_prechecks([passing], change=CODE, baseline=12).passed
    below = evaluate_prechecks([too_few], change=CODE, baseline=12)
    assert not below.passed
    assert evaluate_prechecks([zero], change=CODE, baseline=None).blocking_failures == (zero,)
    assert evaluate_prechecks([unreadable], change=CODE).blocking_failures == (unreadable,)


def test_tests_kind_is_waived_for_docs_only_and_not_judged_without_a_change() -> None:
    tests = check("tests", kind="tests")
    zero = CheckRunResult(tests, 0, "no tests ran in 0.1s\n", executed_tests=0)

    assert evaluate_prechecks([zero], change=DOCS, baseline=10).passed
    # Without a change to classify, only the process exit code is judged.
    assert evaluate_prechecks([zero], change=None, baseline=10).passed


def test_warn_tests_kind_failure_is_only_a_warning() -> None:
    tests = check("tests", kind="tests", mode="warn")
    zero = CheckRunResult(tests, 0, "no tests ran in 0.1s\n", executed_tests=0)

    outcome = evaluate_prechecks([zero], change=CODE, baseline=None)

    assert outcome.passed
    assert outcome.warnings == (zero,)


def test_finding_includes_header_command_status_and_tail() -> None:
    result = CheckRunResult(
        PreReviewCheck(name="lint", cmd=("ruff", "check", ".")),
        1,
        "old line\n" + "x" * 5000 + "\nE501 line too long\n",
    )
    outcome = evaluate_prechecks([result])

    text = format_precheck_finding("abc123", outcome, max_tail_chars=120)

    assert "diff=abc123" in text
    assert "lint (required) - exit code 1" in text
    assert "command: `ruff check .`" in text
    assert "E501 line too long" in text
    assert "old line" not in text
    assert text.endswith("\n")


def test_finding_reports_timeout_and_empty_output() -> None:
    result = CheckRunResult(
        PreReviewCheck(name="slow", cmd=("sleep", "99"), timeout_s=1.5),
        None,
        "",
        timed_out=True,
    )
    outcome = evaluate_prechecks([result])

    text = format_precheck_finding("def456", outcome)

    assert "slow (required) - timed out after 1.5s" in text
    assert "command: `sleep 99`" in text
    assert "output: (empty)" in text


def test_finding_lists_warnings_too() -> None:
    warning = CheckRunResult(
        PreReviewCheck(name="format", cmd=("ruff", "format", "--check"), mode="warn"),
        1,
        "would reformat foo.py\n",
    )
    outcome = evaluate_prechecks([warning])

    text = format_precheck_finding("abc123", outcome)

    assert "format (warn) - exit code 1" in text
    assert "would reformat foo.py" in text


def test_finding_explains_why_a_tests_check_that_exited_zero_failed() -> None:
    tests = check("tests", kind="tests")
    unreadable = CheckRunResult(tests, 0, "all green\n", executed_tests=None)
    too_few = CheckRunResult(tests, 0, "11 passed in 1s\n", executed_tests=11)

    unreadable_text = format_precheck_finding(
        "abc123", evaluate_prechecks([unreadable], change=CODE)
    )
    too_few_text = format_precheck_finding(
        "abc123", evaluate_prechecks([too_few], change=CODE, baseline=12)
    )

    assert "tests (required) - exit code 0" in unreadable_text
    assert "tests gate: no hay salida de tests, o no se pudo leer su resumen" in unreadable_text
    assert "tests gate: se ejecutaron 11 tests y la base ejecuta 12" in too_few_text


def test_a_plain_exit_code_failure_carries_no_tests_gate_reason() -> None:
    text = format_precheck_finding(
        "abc123", evaluate_prechecks([CheckRunResult(check(), 1, "boom\n")], change=CODE)
    )

    assert "tests gate:" not in text

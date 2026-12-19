"""Deterministic checks that run before any LLM gate wakes up.

A repo entry in ``flow.json`` may declare ``pre_review_checks``: commands that run on the
candidate diff before ``herdr-flow review`` (or the watcher's review cycle) prompts a gate.
A required failure bounces the finding straight back to the developer without spending a
model call. Checks with ``mode: "warn"`` only add a minor finding.

This module is pure: parsing, judging the process results and rendering the finding. The
CLI runs the commands and the filesystem adapter stores findings and events.
"""

from __future__ import annotations

import math
import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

from herdr_kit.flow.domain.errors import ConfigError
from herdr_kit.flow.domain.tests_gate import Change, judge_tests

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

type CheckMode = Literal["required", "warn"]
type CheckKind = Literal["generic", "tests"]

DEFAULT_CHECK_TIMEOUT_S = 300.0


@dataclass(frozen=True, slots=True)
class PreReviewCheck:
    """One command configured under ``pre_review_checks`` in a repo entry."""

    name: str
    cmd: tuple[str, ...]
    timeout_s: float = DEFAULT_CHECK_TIMEOUT_S
    mode: CheckMode = "required"
    kind: CheckKind = "generic"


@dataclass(frozen=True, slots=True)
class CheckRunResult:
    """What one pre-review command produced."""

    check: PreReviewCheck
    exit_code: int | None
    output: str
    timed_out: bool = False
    executed_tests: int | None = None


@dataclass(frozen=True, slots=True)
class PrecheckOutcome:
    """The verdict of all configured pre-review checks, split by blocking or advisory."""

    passed: bool
    results: tuple[CheckRunResult, ...]
    blocking_failures: tuple[CheckRunResult, ...]
    warnings: tuple[CheckRunResult, ...]


def parse_pre_review_checks(entry: Mapping[str, object]) -> tuple[PreReviewCheck, ...]:
    """Read the optional ``pre_review_checks`` list from one repo entry.

    Returns ``()`` when the key is absent, so existing configs behave exactly as before.

    Raises:
        ConfigError: the value is not a list, or an entry is malformed.
    """
    if "pre_review_checks" not in entry:
        return ()
    raw = entry.get("pre_review_checks")
    if not isinstance(raw, list):
        raise ConfigError("'pre_review_checks' must be a list of check objects")
    checks: list[PreReviewCheck] = []
    for index, item in enumerate(cast("list[object]", raw)):
        where = f"pre_review_checks[{index}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{where}: expected an object")
        mapping = cast("Mapping[str, object]", item)
        checks.append(_parse_check(mapping, where))
    return tuple(checks)


def _parse_check(item: Mapping[str, object], where: str) -> PreReviewCheck:
    name_raw = item.get("name")
    if not isinstance(name_raw, str) or not name_raw.strip():
        raise ConfigError(f"{where}: 'name' must be a non-empty string")
    name = name_raw.strip()

    command = _parse_command(item.get("cmd"), where)
    timeout = _parse_timeout(item, where)
    mode = _parse_mode(item, where)
    kind = _parse_kind(item, name, where)
    return PreReviewCheck(name=name, cmd=command, timeout_s=timeout, mode=mode, kind=kind)


def _parse_command(raw: object, where: str) -> tuple[str, ...]:
    if isinstance(raw, str):
        try:
            parts = shlex.split(raw)
        except ValueError as exc:
            raise ConfigError(f"{where}: 'cmd' has invalid shell quoting: {exc}") from exc
    elif isinstance(raw, list):
        values = cast("list[object]", raw)
        if not all(isinstance(value, str) for value in values):
            raise ConfigError(f"{where}: 'cmd' list must contain only strings")
        parts = [cast("str", value) for value in values]
    else:
        raise ConfigError(f"{where}: 'cmd' must be a string or a list of strings")
    if not parts or any(not part for part in parts):
        raise ConfigError(f"{where}: 'cmd' must be a non-empty command")
    return tuple(parts)


def _parse_timeout(item: Mapping[str, object], where: str) -> float:
    if "timeout_s" not in item:
        return DEFAULT_CHECK_TIMEOUT_S
    raw = item["timeout_s"]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ConfigError(f"{where}: 'timeout_s' must be a positive number")
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{where}: 'timeout_s' must be a positive number")
    return value


def _parse_mode(item: Mapping[str, object], where: str) -> CheckMode:
    raw = item.get("mode", "required")
    if raw == "required":
        return "required"
    if raw == "warn":
        return "warn"
    raise ConfigError(f"{where}: 'mode' must be 'required' or 'warn'")


def _parse_kind(item: Mapping[str, object], name: str, where: str) -> CheckKind:
    if "kind" not in item:
        return "tests" if name == "tests" else "generic"
    raw = item["kind"]
    if raw == "generic":
        return "generic"
    if raw == "tests":
        return "tests"
    raise ConfigError(f"{where}: 'kind' must be 'generic' or 'tests'")


def _failed(result: CheckRunResult, change: Change | None, baseline: int | None) -> bool:
    if result.timed_out or result.exit_code != 0:
        return True
    if result.check.kind == "tests" and change is not None:
        return not judge_tests(change, result.executed_tests, baseline).ok
    return False


def evaluate_prechecks(
    results: Sequence[CheckRunResult],
    *,
    change: Change | None = None,
    baseline: int | None = None,
) -> PrecheckOutcome:
    """Judge the check results: required failures block, warn failures only advise."""
    ordered = tuple(results)
    failing = [result for result in ordered if _failed(result, change, baseline)]
    blocking = tuple(result for result in failing if result.check.mode == "required")
    warnings = tuple(result for result in failing if result.check.mode == "warn")
    return PrecheckOutcome(
        passed=not blocking,
        results=ordered,
        blocking_failures=blocking,
        warnings=warnings,
    )


def _status(result: CheckRunResult) -> str:
    if result.timed_out:
        return f"timed out after {result.check.timeout_s:g}s"
    if result.exit_code is None:
        return "did not run"
    return f"exit code {result.exit_code}"


def format_precheck_finding(
    diff_hash: str, outcome: PrecheckOutcome, *, max_tail_chars: int = 4000
) -> str:
    """Render a failing precheck outcome as an actionable Markdown finding.

    Each failed check is listed with its command, status (exit code or timeout) and the
    tail of its output, so the developer sees the actual lint/typecheck/test message and
    can fix the root cause instead of guessing.
    """
    failed = [
        result
        for result in outcome.results
        if result in outcome.blocking_failures or result in outcome.warnings
    ]
    if not failed:
        failed = [*outcome.blocking_failures, *outcome.warnings]
    lines = [
        f"<!-- herdr-flow precheck diff={diff_hash} -->",
        f"blocker: deterministic pre-review checks failed for diff {diff_hash}. "
        "Fix the failures below, then re-run the review.",
        "",
    ]
    for result in failed:
        lines.append(f"## {result.check.name} ({result.check.mode}) - {_status(result)}")
        lines.append(f"command: `{shlex.join(result.check.cmd)}`")
        if result.check.kind == "tests" and result.executed_tests is not None:
            lines.append(f"executed tests: {result.executed_tests}")
        limit = max(0, max_tail_chars)
        tail = result.output[-limit:] if limit else ""
        if tail.strip():
            lines.append("output (tail):")
            lines.append("```text")
            lines.append(tail.rstrip())
            lines.append("```")
        else:
            lines.append("output: (empty)")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"

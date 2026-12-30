"""Is a precheck failure the diff's fault, or did the base already fail the same way?

"The base fails too" is not enough: a new error could hide behind an old one. A failure is
pre-existing only when everything the candidate reports is also reported by the base, so any
doubt leaves the failure with the diff, as if there were no baseline.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

from herdr_kit.flow.domain.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from herdr_kit.flow.domain.checks_gate import CheckRunResult

SETTING = "precheck_baseline"
_CANNOT_START = {"[Errno 2]": 127, "[Errno 13]": 126}
"""How a shell reports the reason a command could not be started without one."""
_DEPENDENCY_FILES = re.compile(
    r"(?:.*/)?(?:package\.json|package-lock\.json|npm-shrinkwrap\.json|pnpm-(?:lock|workspace)\.yaml"
    r"|yarn\.lock|bun\.lockb?|\.npmrc|\.nvmrc|\.tool-versions|pyproject\.toml|uv\.lock|poetry\.lock"
    r"|Pipfile(?:\.lock)?|requirements[^/]*\.(?:txt|in)|setup\.(?:py|cfg)|Cargo\.(?:toml|lock)"
    r"|go\.(?:mod|sum|work)|Gemfile(?:\.lock)?|composer\.(?:json|lock)|[^/]*\.prisma|\.gitmodules)"
)
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_MOVES_WITH_ANY_DIFF = re.compile(
    r"/tmp/\S+"  # noqa: S108 (matched in output, never opened)
    r"|\b\d+(?::\d+)+\b|\.\w+:\d+\b|\(\d+,\d+\)|\bline \d+\b|^\d+(?=\s*\|)"  # positions, clocks
    r"|\b\d+(?:\.\d+)?\s?(?:ms|s|m|min)\b"  # durations
    r"|\b\d+ (?:passed|passing|total|filtered out)\b|(?<= passed )\(\d+\)"  # passing tests
    r"|\b\d+ tests?\b(?!\s+fail)"
)
_NOT_A_FAILURE = re.compile(
    r"ok\b.*|(?:PASS|PASSED)\b.*|[✓✔√].*|test .+ \.\.\. (?:ok|ignored)"
    r"|(?:Compiling|Checking|Downloaded) \S+ v\d\S*(?: \(.*\))?"  # cargo's progress
    r"|Finished .+ target\(s\) in .+|Running .+ \(target/.+\)"
)


def baseline_enabled(defaults: Mapping[str, object], entry: Mapping[str, object]) -> bool:
    """``precheck_baseline`` of the repo entry, else of ``defaults``, else off.

    Raises:
        ConfigError: the setting is not a boolean.
    """
    value = entry.get(SETTING, defaults.get(SETTING, False))
    if not isinstance(value, bool):
        raise ConfigError(f"{SETTING!r} must be true or false")
    return value


def moves_dependencies(paths: Iterable[str]) -> bool:
    """Whether a diff may have changed what is installed next to the code.

    The base would run with the diff's dependencies, and fail because of them.
    """
    return any(_DEPENDENCY_FILES.fullmatch(path) for path in paths)


def same_failure(candidate: CheckRunResult, base: CheckRunResult) -> bool:
    """Whether ``base`` fails with everything the failed ``candidate`` reports."""
    if candidate.timed_out != base.timed_out:
        return False
    if candidate.exit_code is None and not candidate.timed_out:
        # It could not even start. The base goes through a shell, which says so with a code.
        expected = [code for errno, code in _CANNOT_START.items() if errno in candidate.output]
        return base.exit_code in expected
    if candidate.exit_code != base.exit_code:
        return False
    reported = _reported(candidate.output)
    return (bool(reported) or candidate.timed_out) and reported <= _reported(base.output)


def _reported(output: str) -> Counter[str]:
    """How often each line appears, ignoring colour, order, passing tests, positions and times.

    Any other number stays: it may count failures or name the test that failed.
    """
    lines = (_ANSI.sub("", line).strip() for line in output.splitlines())
    return Counter(
        _MOVES_WITH_ANY_DIFF.sub("#", line)
        for line in lines
        if line and not _NOT_A_FAILURE.fullmatch(line)
    )

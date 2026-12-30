"""Test evidence for a gate: how many tests really ran, and whether that is enough.

A green gate must not be "true in a vacuum": a suite that executed 0 tests, or fewer than
the base executed, proves nothing. This module is pure: it reads a test runner's summary,
classifies the paths a change touches and judges the count. The CLI supplies the output, the
paths and the base count; the state adapter stores the base count.

Two rules, both configured per gate profile with ``"tests"`` in ``gate_profiles``:

* ``"required"``: a ``pass`` verdict needs a test run with at least one executed test, and
  at least as many as the base. A change that only touches docs or config is waived.
* ``"warn"``: a change with code and no test changes yields a warning, never a failure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable

type Result = Literal["ok", "waived", "fail"]

_EXECUTED = frozenset({"passed", "failed", "xfailed", "xpassed"})
_COUNT = re.compile(r"(\d+) ([a-z]+)", re.IGNORECASE)
_PYTEST = re.compile(
    r"^[=\s]*(?P<body>(?:\d+ [a-z]+(?:, | and )?)+|no tests ran) in [\d.]+s(?: \([\d:]+\))?[=\s]*$",
    re.IGNORECASE,
)
_JS = re.compile(r"^\s*Tests:?\s+(?P<body>\d+ [a-z]+.*)$", re.IGNORECASE)
_JS_NONE = re.compile(r"^\s*No tests found\b", re.IGNORECASE)
_JS_EXECUTED = frozenset({"passed", "failed"})
MAX_OUTPUT_CHARS = 200_000
"""Only the tail of a runner's output is read: the summary is the last thing it prints."""


def executed_count(output: str) -> int | None:
    """Tests a runner executed (passed or failed, never skipped), or ``None`` if unreadable.

    Reads the last summary line of pytest (``5 passed, 1 skipped in 0.3s``,
    ``no tests ran``), Jest (``Tests: 1 failed, 4 passed, 5 total``) and Vitest
    (``Tests  4 passed | 1 failed (5)``).
    """
    found: int | None = None
    for line in output[-MAX_OUTPUT_CHARS:].splitlines():
        if (match := _PYTEST.match(line)) is not None:
            found = _sum(match["body"], _EXECUTED)
        elif (match := _JS.match(line)) is not None:
            found = _sum(match["body"], _JS_EXECUTED)
        elif _JS_NONE.match(line):
            found = 0
    return found


def _sum(body: str, names: frozenset[str]) -> int:
    return sum(int(n) for n, name in _COUNT.findall(body) if name.lower() in names)


_DOC_SUFFIXES = frozenset({".md", ".rst", ".txt", ".adoc"})
_CONFIG_SUFFIXES = frozenset(
    {".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".lock", ".env", ".properties"}
)
_ASSET_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp"})
_NON_CODE_DIRS = frozenset({"docs", "doc", ".github", ".vscode", ".husky"})
_NON_CODE_NAMES = frozenset({"license", "licence", "notice", "codeowners", "dockerfile"})
_TEST_DIRS = frozenset({"tests", "test", "__tests__", "spec", "specs", "e2e"})
_TEST_NAME = re.compile(r"(^test_.+\.py$|.+_test\.py$|^conftest\.py$|.+\.(test|spec)\.[a-z]+$)")


@dataclass(frozen=True, slots=True)
class Change:
    """What a diff touches, by path only."""

    code: bool
    tests: bool

    @property
    def runs_tests(self) -> bool:
        """A change to code or to tests is one a green suite is evidence about."""
        return self.code or self.tests

    @property
    def untested(self) -> bool:
        """Code changed and no test came with it."""
        return self.code and not self.tests


def classify(paths: Iterable[str]) -> Change:
    """``code``: some path is neither a test, a doc, a config nor an asset."""
    code = tests = False
    for raw in paths:
        path = PurePosixPath(raw)
        if is_test(path):
            tests = True
        elif not _is_non_code(path):
            code = True
    return Change(code=code, tests=tests)


def is_test(path: PurePosixPath) -> bool:
    """A test file by its name, or any file under a test folder."""
    return bool(_TEST_NAME.match(path.name)) or any(p in _TEST_DIRS for p in path.parts[:-1])


def _is_non_code(path: PurePosixPath) -> bool:
    name = path.name.lower()
    suffix = path.suffix.lower()
    return (
        suffix in _DOC_SUFFIXES
        or suffix in _CONFIG_SUFFIXES
        or suffix in _ASSET_SUFFIXES
        or name.startswith(".")
        or name in _NON_CODE_NAMES
        or any(part in _NON_CODE_DIRS for part in path.parts[:-1])
    )


@dataclass(frozen=True, slots=True)
class TestsOutcome:
    """The judgement on a ``pass`` verdict that must be backed by a test run."""

    __test__ = False  # not a pytest class

    result: Result
    reason: str

    @property
    def ok(self) -> bool:
        return self.result != "fail"


def judge_tests(change: Change, executed: int | None, baseline: int | None) -> TestsOutcome:
    """``executed``: tests the run reported (``None``: no output, or none readable);
    ``baseline``: tests the base ran (``None``: not known yet, only ``> 0`` is demanded).
    """
    if not change.runs_tests:
        return TestsOutcome("waived", "el cambio solo toca docs o config")
    if executed is None:
        return TestsOutcome("fail", "no hay salida de tests, o no se pudo leer su resumen")
    if executed == 0:
        return TestsOutcome("fail", "se ejecutaron 0 tests")
    if baseline is not None and executed < baseline:
        return TestsOutcome("fail", f"se ejecutaron {executed} tests y la base ejecuta {baseline}")
    return TestsOutcome("ok", f"{executed} tests ejecutados")


UNTESTED_WARNING = (
    "warning (no bloquea): el cambio toca código y no trae tests nuevos ni modificados. "
    "Si el comportamiento cambia, sumá un test; si no, ignorá este aviso."
)


def untested_warning(change: Change) -> str | None:
    """The warning for a change with code and no tests; docs or config alone say nothing."""
    return UNTESTED_WARNING if change.untested else None

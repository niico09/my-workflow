"""Deterministic guard against manipulated or weakened tests in a diff.

Pure analysis of a unified git diff for JS/TS (jest/vitest) and Python (pytest/unittest).
Detects deleted tests, newly skipped/focused tests, removed or weakened assertions,
mass snapshot updates, weakened coverage thresholds or test exclusions, and tests
co-modified alongside the production file they cover without explicit justification.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal

from herdr_kit.flow.domain.checks_gate import PreReviewCheck
from herdr_kit.flow.domain.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Mapping

type TestIntegritySeverity = Literal["warn", "required"]
type TestIntegrityKind = Literal[
    "deleted-test",
    "skipped-or-focused-test",
    "weakened-assertion",
    "mass-snapshot-update",
    "coverage-or-config-weakened",
    "co-modified-test",
]

DEFAULT_TEST_INTEGRITY_SEVERITY: TestIntegritySeverity = "warn"
DEFAULT_SNAPSHOT_FILE_THRESHOLD = 3
DEFAULT_SNAPSHOT_LINE_THRESHOLD = 20

_DIFF_HEADER = re.compile(r"^diff --git a/(.+?) b/(.+)$")
_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

_JS_TEST_FILE = re.compile(
    r"(?:^|/)(?:__tests__/.*|.*\.(?:test|spec)\.(?:[cm]?[jt]sx?))$", re.IGNORECASE
)
_PY_TEST_FILE = re.compile(
    r"(?:^|/)(?:tests?/.*\.py|test_[^/]+\.py|[^/]+_test\.py)$", re.IGNORECASE
)
_SNAPSHOT_FILE = re.compile(r"(?:^|/)__snapshots__/|\.snap$", re.IGNORECASE)
_CONFIG_NAMES = frozenset(
    {
        "package.json",
        "pyproject.toml",
        "pytest.ini",
        "setup.cfg",
        ".coveragerc",
        "tox.ini",
    }
)
_CONFIG_PREFIXES = ("jest.config.", "vitest.config.")
_CODE_SUFFIXES = frozenset({".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"})

_TEST_DEF_PATTERNS = (
    re.compile(r"^\s*(?:async\s+)?def\s+test_\w+\s*\("),
    re.compile(r"^\s*(?:it|test|describe)\s*\("),
)
_SKIP_OR_FOCUS_PATTERNS = (
    re.compile(r"\b(?:it|test|describe)\.(?:skip|only|todo)\s*\("),
    re.compile(r"\b(?:xit|xtest|xdescribe|fit|fdescribe)\s*\("),
    re.compile(r"@pytest\.mark\.(?:skip|skipif|xfail)\b"),
    re.compile(r"\bpytest\.(?:skip|xfail)\s*\("),
    re.compile(r"@unittest\.skip(?:If|Unless)?\b"),
)
_ASSERTION_PATTERNS = (
    re.compile(r"\bexpect\s*\("),
    re.compile(r"^\s*assert\b"),
    re.compile(r"\bself\.assert\w+\s*\("),
)
_STRONG_JS_MATCHER = re.compile(r"\.(?:toBe|toEqual|toStrictEqual|toHaveBeenCalledWith)\s*\(")
_WEAK_JS_MATCHER = re.compile(
    r"\.(?:toBeTruthy|toBeDefined)\s*\(\)|expect\.anything\s*\(\)|expect\(\s*true\s*\)\.toBe\(\s*true\s*\)"
)
_STRONG_PY_ASSERT = re.compile(r"^\s*assert\b.*(?:==|!=|<=|>=|<|>|\bin\b)|\bassertEqual\s*\(")
_WEAK_PY_ASSERT = re.compile(
    r"^\s*assert\s+(?:True\b|[A-Za-z_]\w*\s+is\s+not\s+None\b|[A-Za-z_]\w*\s*$)"
)
_COVERAGE_THRESHOLD = re.compile(
    r"(?:branches|functions|lines|statements|fail_under|cov-fail-under)\s*[:=]\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_CONFIG_EXCLUSION = re.compile(
    r"\b(?:testPathIgnorePatterns|coveragePathIgnorePatterns|norecursedirs|collect_ignore|omit)\b|--ignore=|\"exclude\"\s*:|\bexclude\s*[:=]",
    re.IGNORECASE,
)
_JUSTIFICATION_RE = re.compile(
    r"test-change-justified|justificaci[oó]n|breaking\s+change|spec\s+changed|intentional\s+behavior\s+change",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class TestIntegrityFinding:
    """One suspicious test manipulation signal found in the diff."""

    kind: TestIntegrityKind
    file: str
    line: int | None
    detail: str

    def to_document(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "file": self.file,
            "line": self.line,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class TestIntegrityReport:
    """Outcome of the deterministic test-integrity check over a diff."""

    findings: tuple[TestIntegrityFinding, ...]
    severity: TestIntegritySeverity = DEFAULT_TEST_INTEGRITY_SEVERITY

    @property
    def has_findings(self) -> bool:
        return bool(self.findings)

    @property
    def passed(self) -> bool:
        return not self.findings or self.severity == "warn"

    def to_document(self) -> dict[str, object]:
        return {
            "severity": self.severity,
            "passed": self.passed,
            "findings_count": len(self.findings),
            "findings": [f.to_document() for f in self.findings],
        }


@dataclass(slots=True)
class _FileDiff:
    path: str
    deleted: bool = False
    added_file: bool = False
    removed: list[tuple[int | None, str]] = field(default_factory=list[tuple[int | None, str]])
    added: list[tuple[int | None, str]] = field(default_factory=list[tuple[int | None, str]])


def parse_test_integrity_severity(entry: Mapping[str, object]) -> TestIntegritySeverity | None:
    """Read optional ``test_integrity`` ("warn"|"required") from a repo entry in flow.json."""
    if "test_integrity" not in entry:
        return None
    raw = entry.get("test_integrity")
    if raw is None or raw is False:
        return None
    if raw is True:
        return DEFAULT_TEST_INTEGRITY_SEVERITY
    if raw in ("warn", "required"):
        return "warn" if raw == "warn" else "required"
    msg = "'test_integrity' must be 'warn', 'required', or boolean"
    raise ConfigError(msg)


def integrity_check_as_precheck(severity: TestIntegritySeverity) -> PreReviewCheck:
    """Build the built-in PreReviewCheck entry for ``herdr-flow check-tests``."""
    return PreReviewCheck(
        name="test-integrity",
        cmd=("herdr-flow", "check-tests", "--severity", severity),
        mode=severity,
        kind="generic",
    )


def analyze_test_integrity_diff(
    diff_text: str,
    *,
    severity: TestIntegritySeverity = DEFAULT_TEST_INTEGRITY_SEVERITY,
    justification_text: str = "",
    snapshot_file_threshold: int = DEFAULT_SNAPSHOT_FILE_THRESHOLD,
    snapshot_line_threshold: int = DEFAULT_SNAPSHOT_LINE_THRESHOLD,
) -> TestIntegrityReport:
    """Inspect a unified git diff for manipulated, deleted, or weakened tests."""
    files = _parse_unified_diff(diff_text)
    findings: list[TestIntegrityFinding] = []
    justified = bool(_JUSTIFICATION_RE.search(justification_text)) or any(
        _JUSTIFICATION_RE.search(line) for f in files for _, line in f.added
    )

    for f in files:
        if _is_test_file(f.path):
            _check_test_file(f, findings)
        if _is_config_file(f.path):
            _check_config_file(f, findings)

    _check_snapshots(files, findings, snapshot_file_threshold, snapshot_line_threshold)
    if not justified:
        _check_co_modified_tests(files, findings)

    return TestIntegrityReport(findings=tuple(findings), severity=severity)


def render_test_integrity_report(report: TestIntegrityReport) -> str:
    """Render a human-readable summary of the test-integrity check."""
    if not report.findings:
        return f"test-integrity ({report.severity}): ok (no suspicious test changes)"
    status = "BLOCK" if not report.passed else "WARN"
    lines = [
        f"test-integrity ({report.severity}, {status}): "
        f"{len(report.findings)} suspicious test change(s) detected"
    ]
    for item in report.findings:
        loc = f"{item.file}:{item.line}" if item.line is not None else item.file
        lines.append(f"  - [{item.kind}] {loc}: {item.detail}")
    return "\n".join(lines)


def _parse_unified_diff(diff_text: str) -> list[_FileDiff]:
    files: list[_FileDiff] = []
    current: _FileDiff | None = None
    new_line = 0
    for raw in diff_text.splitlines():
        header = _DIFF_HEADER.match(raw)
        if header:
            current = _FileDiff(path=header.group(2))
            files.append(current)
            new_line = 0
            continue
        if current is None:
            continue
        if raw.startswith("deleted file mode") or raw == "+++ /dev/null":
            current.deleted = True
            continue
        if raw.startswith("new file mode") or raw == "--- /dev/null":
            current.added_file = True
            continue
        hunk = _HUNK_HEADER.match(raw)
        if hunk:
            new_line = int(hunk.group(1))
            continue
        if raw.startswith("+++") or raw.startswith("---"):
            continue
        if raw.startswith("+"):
            current.added.append((new_line or None, raw[1:]))
            new_line += 1
        elif raw.startswith("-"):
            current.removed.append((None, raw[1:]))
        elif raw.startswith(" "):
            new_line += 1
    return files


def _is_test_file(path: str) -> bool:
    return bool(_JS_TEST_FILE.search(path) or _PY_TEST_FILE.search(path))


def _is_config_file(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    return name in _CONFIG_NAMES or any(name.startswith(p) for p in _CONFIG_PREFIXES)


def _check_test_file(f: _FileDiff, findings: list[TestIntegrityFinding]) -> None:
    if f.deleted:
        findings.append(
            TestIntegrityFinding(
                kind="deleted-test",
                file=f.path,
                line=None,
                detail="test file deleted in diff",
            )
        )
        return

    removed_defs = sum(
        1 for _, line in f.removed if any(p.search(line) for p in _TEST_DEF_PATTERNS)
    )
    added_defs = sum(1 for _, line in f.added if any(p.search(line) for p in _TEST_DEF_PATTERNS))
    if removed_defs > added_defs:
        findings.append(
            TestIntegrityFinding(
                kind="deleted-test",
                file=f.path,
                line=None,
                detail=f"{removed_defs - added_defs} test block(s)/function(s) removed",
            )
        )

    for line_no, line in f.added:
        if any(p.search(line) for p in _SKIP_OR_FOCUS_PATTERNS):
            findings.append(
                TestIntegrityFinding(
                    kind="skipped-or-focused-test",
                    file=f.path,
                    line=line_no,
                    detail=f"added skip/only/todo marker: {line.strip()[:100]}",
                )
            )

    _check_assertions(f, findings)


def _check_assertions(f: _FileDiff, findings: list[TestIntegrityFinding]) -> None:
    rem_asserts = sum(
        1 for _, line in f.removed if any(p.search(line) for p in _ASSERTION_PATTERNS)
    )
    add_asserts = sum(1 for _, line in f.added if any(p.search(line) for p in _ASSERTION_PATTERNS))
    if rem_asserts > add_asserts:
        findings.append(
            TestIntegrityFinding(
                kind="weakened-assertion",
                file=f.path,
                line=None,
                detail=f"net assertions reduced ({rem_asserts} removed vs {add_asserts} added)",
            )
        )
    has_strong_js = any(_STRONG_JS_MATCHER.search(line) for _, line in f.removed)
    weak_js = next(((ln, line) for ln, line in f.added if _WEAK_JS_MATCHER.search(line)), None)
    if has_strong_js and weak_js is not None:
        findings.append(
            TestIntegrityFinding(
                kind="weakened-assertion",
                file=f.path,
                line=weak_js[0],
                detail=f"strict matcher replaced with weaker assertion: {weak_js[1].strip()[:100]}",
            )
        )
    has_strong_py = any(_STRONG_PY_ASSERT.search(line) for _, line in f.removed)
    weak_py = next(((ln, line) for ln, line in f.added if _WEAK_PY_ASSERT.search(line)), None)
    if has_strong_py and weak_py is not None:
        findings.append(
            TestIntegrityFinding(
                kind="weakened-assertion",
                file=f.path,
                line=weak_py[0],
                detail=f"strict assert replaced with weaker check: {weak_py[1].strip()[:80]}",
            )
        )


def _check_snapshots(
    files: list[_FileDiff],
    findings: list[TestIntegrityFinding],
    file_threshold: int,
    line_threshold: int,
) -> None:
    snaps = [f for f in files if _SNAPSHOT_FILE.search(f.path)]
    if not snaps:
        return
    changed_lines = sum(len(f.added) + len(f.removed) for f in snaps)
    if len(snaps) >= file_threshold or changed_lines >= line_threshold:
        findings.append(
            TestIntegrityFinding(
                kind="mass-snapshot-update",
                file=snaps[0].path,
                line=None,
                detail=f"{len(snaps)} snapshot file(s) changed ({changed_lines} lines)",
            )
        )


def _check_config_file(f: _FileDiff, findings: list[TestIntegrityFinding]) -> None:
    rem_thresholds: dict[str, float] = {}
    for _, line in f.removed:
        for match in _COVERAGE_THRESHOLD.finditer(line):
            key = match.group(0).split(":")[0].split("=")[0].strip().lower()
            rem_thresholds[key] = float(match.group(1))
    for line_no, line in f.added:
        for match in _COVERAGE_THRESHOLD.finditer(line):
            key = match.group(0).split(":")[0].split("=")[0].strip().lower()
            new_val = float(match.group(1))
            old_val = rem_thresholds.get(key)
            if old_val is not None and new_val < old_val:
                findings.append(
                    TestIntegrityFinding(
                        kind="coverage-or-config-weakened",
                        file=f.path,
                        line=line_no,
                        detail=f"coverage threshold '{key}' lowered ({old_val:g} -> {new_val:g})",
                    )
                )
        if _CONFIG_EXCLUSION.search(line):
            findings.append(
                TestIntegrityFinding(
                    kind="coverage-or-config-weakened",
                    file=f.path,
                    line=line_no,
                    detail=f"test/coverage exclusion added: {line.strip()[:100]}",
                )
            )


def _check_co_modified_tests(files: list[_FileDiff], findings: list[TestIntegrityFinding]) -> None:
    prod_stems = {
        _normalized_stem(f.path)
        for f in files
        if not _is_test_file(f.path)
        and not _is_config_file(f.path)
        and not _SNAPSHOT_FILE.search(f.path)
        and PurePosixPath(f.path).suffix.lower() in _CODE_SUFFIXES
    }
    if not prod_stems:
        return
    for f in files:
        if not _is_test_file(f.path) or f.added_file or f.deleted:
            continue
        stem = _normalized_stem(f.path)
        if stem in prod_stems:
            findings.append(
                TestIntegrityFinding(
                    kind="co-modified-test",
                    file=f.path,
                    line=None,
                    detail=(
                        f"existing test for '{stem}' modified in the same diff as production code "
                        "without justification (add 'test-change-justified:' if intentional)"
                    ),
                )
            )


def _normalized_stem(path: str) -> str:
    name = PurePosixPath(path).name.lower()
    for suffix in (
        ".test.tsx",
        ".test.ts",
        ".test.jsx",
        ".test.js",
        ".spec.tsx",
        ".spec.ts",
        ".spec.jsx",
        ".spec.js",
    ):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    stem = PurePosixPath(name).stem
    if stem.startswith("test_"):
        return stem.removeprefix("test_")
    if stem.endswith("_test"):
        return stem.removesuffix("_test")
    return stem

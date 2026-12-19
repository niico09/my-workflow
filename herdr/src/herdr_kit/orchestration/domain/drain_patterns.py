"""Repeated drain findings mined into deterministic promotion rules (read-only).

Pure analysis for ``herdr-orq drain-patterns``. Archived findings are grouped into
deterministic categories (redundant comments, commented-out code, broad/swallowed
exceptions, missing tests, typing/annotation issues, architecture/import coupling, and a
normalized fallback key for everything else). Every pattern carries a concrete promotion
suggestion (lint rule, pyright check, import-linter contract or regression test) instead
of growing prose guidance such as AGENTS.md or skills.

Every text and sample passes through :func:`mask_secrets`, so no credential or secret
shape can leak into the report.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from herdr_kit.flow.domain.impossible import mask_secrets

if TYPE_CHECKING:
    from collections.abc import Iterable

type SuggestionKind = Literal["lint", "types", "import-contract", "regression-test"]

DEFAULT_MIN_COUNT = 2

_HEADER = re.compile(r"<!--\s*herdr-flow\s+role=(\S+)\s+diff=\S+\s*-->")
_SEVERITY = re.compile(r"\b(blocker|major|minor)\b", re.IGNORECASE)
_SEVERITY_PREFIX = re.compile(
    r"^\s*(?:[-*]\s*)?(?:\*\*)?(?:blocker|major|minor)(?:\*\*)?\s*[:\-]\s*",
    re.IGNORECASE,
)
_LINE_REFERENCE = re.compile(r":\d+(?:-\d+)?\b")
_SAMPLE_LIMIT = 200
_KEY_LIMIT = 120

# Order matters: a finding can contain several keywords; the first matching category wins.
_COMMENTED_OUT_CODE = (
    re.compile(r"\bcommented[ -]?out\s+(?:code|lines?|block)\b", re.IGNORECASE),
    re.compile(r"\bremove\s+(?:the\s+)?commented[ -]?out\b", re.IGNORECASE),
    re.compile(r"\bcomment(?:ed)?\s+(?:out\s+)?dead\s+code\b", re.IGNORECASE),
    re.compile(
        r"(?m)^[\s`]*(?:#|//)\s*(?:"
        r"def\s+\w+\s*\(|class\s+\w+|return\b|if\s+\(?|for\s+\(?|while\s+\(?|"
        r"import\s+\w+|from\s+[\w.]+\s+import\b|const\s+\w+|let\s+\w+|var\s+\w+|"
        r"function\s+\w+|console\.\w+|print\s*\(|assert\s+\w|with\s+\w+.*:|"
        r"[A-Za-z_][\w.]*\s*=\s*[^=])",
        re.IGNORECASE,
    ),
)

_REDUNDANT_COMMENT = (
    re.compile(
        r"\b(?:redundant|obvious|unnecessary|noisy|superfluous|trivial|pointless|useless)"
        r"\s+comments?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bcomments?\s+(?:just\s+|only\s+)?(?:restates?|repeats?|states?)\b", re.IGNORECASE
    ),
    re.compile(r"\brestates?\s+(?:the\s+)?(?:obvious\s+)?(?:code|logic|what)\b", re.IGNORECASE),
    re.compile(r"\bstate(?:s)?\s+the\s+obvious\b", re.IGNORECASE),
    re.compile(r"\bself[ -]?explanatory\b[^\n]*\bcomments?\b", re.IGNORECASE),
    re.compile(
        r"\bcomments?\b[^\n]*\b(?:adds?\s+no|no\s+new)\s+(?:value|information)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bwhat\s+the\s+code\s+(?:already\s+)?says\b", re.IGNORECASE),
    re.compile(
        r"(?m)^[\s`]*(?:#|//)\s*(?:"
        r"increment|decrement|increases?|decreases?|sets?|gets?|returns?|loops?|iterates?|"
        r"creates?|initializes?|prints?|logs?|checks?|calls?|assigns?|adds?|removes?|"
        r"opens?|closes?)\b[^\n]*$",
        re.IGNORECASE,
    ),
)

_BROAD_EXCEPTION = (
    re.compile(
        r"\b(?:broad|blind|bare|catch[ -]?all|generic)\s+(?:except(?:ion)?|catch|catch[ -]?all)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:swallow(?:s|ed|ing)?|silenc(?:e|es|ed|ing))(?:\s+\w+){0,3}"
        r"\s+(?:exception|error)s?\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bexcept(?:ion)?\b[^\n]*\b(?:pass|swallow|silently|ignored?)\b", re.IGNORECASE),
    re.compile(r"\bexcept\s+(?:Exception|BaseException)\b"),
    re.compile(r"\bexcept\s*:"),
    re.compile(r"\bpass\s+(?:in|inside|on)\s+(?:the\s+)?except\b", re.IGNORECASE),
    re.compile(
        r"\b(?:error|exception)\s+(?:is\s+)?(?:swallowed|silently ignored)\b", re.IGNORECASE
    ),
    re.compile(r"\bcatch\s*\([^)]*\)\s*\{\s*(?:console\.\w+\([^)]*\)\s*;?\s*)?\}", re.IGNORECASE),
)

_MISSING_TESTS = (
    re.compile(
        r"\bmissing\s+(?:a\s+|the\s+)?(?:regression\s+|unit\s+|integration\s+)?tests?\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bno\s+(?:regression\s+|unit\s+|integration\s+)?tests?\b", re.IGNORECASE),
    re.compile(
        r"\b(?:add|write|include|needs?|missing|requires?|required)\s+(?:a\s+|an\s+)?"
        r"(?:regression\s+|unit\s+|integration\s+|new\s+)?tests?\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:untested|without\s+tests?|lacks?\s+tests?|test\s+coverage)\b", re.IGNORECASE),
    re.compile(r"\bcovered\s+by\s+(?:no\s+)?tests?\b", re.IGNORECASE),
    re.compile(r"\bregression\s+test\b", re.IGNORECASE),
    re.compile(r"\btests?\s+(?:are\s+)?missing\b", re.IGNORECASE),
    re.compile(r"\bnot\s+covered\s+by\s+(?:any\s+)?tests?\b", re.IGNORECASE),
    re.compile(r"\bzero\s+tests\s+executed\b", re.IGNORECASE),
)

_TYPING = (
    re.compile(r"\btype(?:d)?\s*(?:hint|annotation|checker|checking)s?\b", re.IGNORECASE),
    re.compile(
        r"\b(?:missing|add|use|needs?|annotate)\b[^\n]{0,40}\b"
        r"(?:annotations?|type\s+hints?|return\s+type|parameter\s+type)s?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:untyped|missing\s+return\s+type|unknown\s+type|type\s+is\s+unknown)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:pyright|mypy)\b", re.IGNORECASE),
    re.compile(r"\b(?:use|avoid|replace)\s+[`']?Any\b"),
    re.compile(r"\bannotat(?:e|ed|ion|ions)\b", re.IGNORECASE),
)

_ARCHITECTURE_COUPLING = (
    re.compile(
        r"\b(?:import[- ]?linter|import\s+contract|forbidden\s+import|circular\s+import|"
        r"import\s+coupling|cross[- ]layer|layer\s+violation|architecture\s+"
        r"(?:boundary|violation|rule|layer|contract)|dependency\s+(?:direction|rule|inversion)|"
        r"module\s+boundary|boundary\s+violation|coupling)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:should|must|may)\s+not\s+import\b|\bcannot\s+import\b|\bnever\s+import\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bimports?\s+(?:from\s+)?(?:the\s+)?"
        r"(?:adapters?|cli|application|domain|infrastructure|presentation)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:domain|application|cli|adapter)\b[^\n]{0,30}\bimports?\b",
        re.IGNORECASE,
    ),
)


@dataclass(frozen=True, slots=True)
class ArchivedFinding:
    """One finding file read from a flow's archive."""

    flow: str
    round_name: str
    filename: str
    role: str
    severity: str
    text: str


@dataclass(frozen=True, slots=True)
class PatternSuggestion:
    """A deterministic check to promote a repeated finding into."""

    kind: SuggestionKind
    rule_hint: str
    rationale: str

    def to_document(self) -> dict[str, object]:
        return {"kind": self.kind, "rule_hint": self.rule_hint, "rationale": self.rationale}


@dataclass(frozen=True, slots=True)
class DrainPattern:
    """One repeated finding pattern with its promotion suggestion."""

    category: str
    key: str
    count: int
    flows: tuple[str, ...]
    severities: tuple[str, ...]
    sample: str
    suggestion: PatternSuggestion

    def __post_init__(self) -> None:
        masked = mask_secrets(self.sample)
        if masked != self.sample:
            object.__setattr__(self, "sample", masked)

    def to_document(self) -> dict[str, object]:
        return {
            "category": self.category,
            "key": self.key,
            "count": self.count,
            "flows": list(self.flows),
            "severities": list(self.severities),
            "sample": mask_secrets(self.sample),
            "suggestion": self.suggestion.to_document(),
        }


@dataclass(frozen=True, slots=True)
class DrainPatternsReport:
    """All patterns above the threshold, sorted by count descending then key."""

    total_findings: int
    min_count: int
    patterns: tuple[DrainPattern, ...]

    def to_document(self) -> dict[str, object]:
        return {
            "total_findings": self.total_findings,
            "min_count": self.min_count,
            "patterns": [pattern.to_document() for pattern in self.patterns],
        }


@dataclass(slots=True)
class _Group:
    category: str
    key: str
    flows: set[str] = field(default_factory=set[str])
    severities: set[str] = field(default_factory=set[str])
    count: int = 0
    sample: str = ""


def parse_archived_finding(
    flow: str, round_name: str, filename: str, content: str
) -> ArchivedFinding:
    """Parse role, severity and body from one archived Markdown finding (masked)."""
    header = _HEADER.search(content)
    body = _HEADER.sub("", content).strip()
    role = header.group(1) if header else _role_from_filename(filename)
    severity_match = _SEVERITY.search(body)
    severity = severity_match.group(1).lower() if severity_match else "unknown"
    return ArchivedFinding(
        flow=mask_secrets(flow),
        round_name=mask_secrets(round_name),
        filename=mask_secrets(filename),
        role=mask_secrets(role),
        severity=severity,
        text=mask_secrets(body),
    )


def mine_drain_patterns(
    findings: Iterable[ArchivedFinding], *, min_count: int = DEFAULT_MIN_COUNT
) -> DrainPatternsReport:
    """Group findings deterministically and keep patterns seen at least ``min_count`` times."""
    if min_count < 1:
        msg = f"min_count must be at least 1, got {min_count}"
        raise ValueError(msg)
    ordered = sorted(findings, key=_finding_sort_key)
    groups: dict[tuple[str, str], _Group] = {}
    for finding in ordered:
        text = mask_secrets(finding.text).strip()
        category, key = _classify(text)
        group = groups.setdefault((category, key), _Group(category, key))
        if group.count == 0:
            group.sample = _sample(text)
        group.count += 1
        group.flows.add(mask_secrets(finding.flow))
        group.severities.add(_severity_of(finding.severity))
    patterns = [
        DrainPattern(
            category=group.category,
            key=mask_secrets(group.key),
            count=group.count,
            flows=tuple(sorted(group.flows)),
            severities=tuple(sorted(group.severities)),
            sample=mask_secrets(group.sample),
            suggestion=_suggestion(group.category),
        )
        for group in groups.values()
        if group.count >= min_count
    ]
    patterns.sort(key=lambda pattern: (-pattern.count, pattern.key, pattern.category))
    return DrainPatternsReport(
        total_findings=len(ordered),
        min_count=min_count,
        patterns=tuple(patterns),
    )


def _finding_sort_key(finding: ArchivedFinding) -> tuple[str, str, str, str]:
    return (
        mask_secrets(finding.flow),
        mask_secrets(finding.round_name),
        mask_secrets(finding.filename),
        mask_secrets(finding.text),
    )


def _role_from_filename(filename: str) -> str:
    stem = filename.removesuffix(".md")
    prefix = stem.split("-", 1)[0]
    return prefix or "unknown"


def _severity_of(raw: str) -> str:
    text = mask_secrets(raw).strip().lower()
    return text or "unknown"


def _sample(text: str) -> str:
    one_line = " ".join(_SEVERITY_PREFIX.sub("", text, count=1).split())
    if len(one_line) <= _SAMPLE_LIMIT:
        return one_line or "(empty finding)"
    return one_line[:_SAMPLE_LIMIT].rstrip() + "..."


def _classify(text: str) -> tuple[str, str]:
    for category, patterns in (
        ("commented-out-code", _COMMENTED_OUT_CODE),
        ("redundant-comment", _REDUNDANT_COMMENT),
        ("broad-exception", _BROAD_EXCEPTION),
        ("missing-tests", _MISSING_TESTS),
        ("typing", _TYPING),
        ("architecture-coupling", _ARCHITECTURE_COUPLING),
    ):
        if any(pattern.search(text) for pattern in patterns):
            return category, category
    return "other", _normalize_key(text)


def _normalize_key(text: str) -> str:
    normalized = _SEVERITY_PREFIX.sub("", text, count=1)
    normalized = _LINE_REFERENCE.sub(":line", normalized)
    normalized = re.sub(r"[^a-z0-9]+", " ", normalized.lower())
    normalized = " ".join(normalized.split())[:_KEY_LIMIT].strip()
    return normalized or "empty"


def _suggestion(category: str) -> PatternSuggestion:
    suggestions: dict[str, PatternSuggestion] = {
        "redundant-comment": PatternSuggestion(
            kind="lint",
            rule_hint=(
                "custom lint rule with a root-cause message rejecting comments that restate "
                "the code"
            ),
            rationale=(
                "A deterministic comment lint stops obvious comments before review instead of "
                "growing AGENTS.md or skills."
            ),
        ),
        "commented-out-code": PatternSuggestion(
            kind="lint",
            rule_hint="ruff ERA001 (flake8-eradicate) enabled in pyproject.toml",
            rationale="Ruff ERA001 rejects commented-out code deterministically before review.",
        ),
        "broad-exception": PatternSuggestion(
            kind="lint",
            rule_hint=(
                "ruff BLE001 (flake8-blind-except), plus a custom lint rule with a root-cause "
                "message for swallowed exceptions"
            ),
            rationale="Lint catches broad or swallowed exceptions at edit time instead of review.",
        ),
        "missing-tests": PatternSuggestion(
            kind="regression-test",
            rule_hint="add a regression test pinning the uncovered behavior (gate tests required)",
            rationale="A regression test pins the behavior and fails again without the fix.",
        ),
        "typing": PatternSuggestion(
            kind="types",
            rule_hint="pyright strict type check (enabled in pyproject.toml) failing untyped code",
            rationale="Pyright strict enforces annotations without a prose reminder.",
        ),
        "architecture-coupling": PatternSuggestion(
            kind="import-contract",
            rule_hint="import-linter contract forbidding the observed import/layer boundary",
            rationale="An import-linter contract makes the boundary executable on regression.",
        ),
        "other": PatternSuggestion(
            kind="regression-test",
            rule_hint=(
                "promote this repeated finding to a custom lint rule with a root-cause message, "
                "or a regression test"
            ),
            rationale=(
                "Repeated findings become executable checks instead of growing AGENTS.md or skills."
            ),
        ),
    }
    return suggestions.get(category, suggestions["other"])

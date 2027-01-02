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

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal, cast

from herdr_kit.flow.domain.impossible import mask_secrets

if TYPE_CHECKING:
    from collections.abc import Iterable

type SuggestionKind = Literal["lint", "types", "import-contract", "regression-test"]

DEFAULT_MIN_COUNT = 2

type RegistryStatus = Literal["promoted", "dismissed", "rejected"]
DEFAULT_MIN_ROUNDS = 1

# Findings the flow itself writes (precheck failures, the tests guard, the spec and
# scope checks): they are already deterministic checks, so mining them only adds noise.
_FLOW_FINDING_FILE = re.compile(
    r"^(?:warn-)?precheck-|(?:^|-)tests-[0-9a-f]{16}\.md$|^warn-(?:untested|scope)-|-spec-[0-9a-f]{16}\.md$"
)
_FLOW_FINDING_TEXT = (
    re.compile(r"deterministic pre-review checks failed", re.IGNORECASE),
    re.compile(r"warning \(no bloquea\): el cambio toca c[oó]digo", re.IGNORECASE),
    re.compile(r"no puede aprobar este diff sin tests", re.IGNORECASE),
    re.compile(r"^\s*(?:blocker:\s*)?spec check:", re.IGNORECASE),
)
# A body that is only shell or template placeholders ("$1", "\${VAR}", "%s") says nothing.
_PLACEHOLDER_ONLY = re.compile(r"^(?:\$\{?\w+\}?|%[sd]|\{\w*\}|[\s\-_.,:;*``])+$")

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


def repo_of_flow(flow: str) -> str:
    """The repo of a flow key: `repo@branch` belongs to `repo`."""
    return flow.split("@", 1)[0] or flow


def is_noise(finding: ArchivedFinding) -> bool:
    """Whether a finding carries no review signal worth promoting.

    Placeholder-only bodies (a shell `$1` captured by mistake) and the notices the flow
    writes itself (precheck failures, the tests guard, the spec check) are noise.
    """
    name = finding.filename
    if _FLOW_FINDING_FILE.search(name):
        return True
    text = _HEADER.sub("", finding.text).strip()
    if not text or _PLACEHOLDER_ONLY.match(text):
        return True
    return any(pattern.search(text) for pattern in _FLOW_FINDING_TEXT)


@dataclass(frozen=True, slots=True)
class DrainPattern:
    """One repeated finding pattern of one repo, with its promotion suggestion."""

    category: str
    key: str
    count: int
    flows: tuple[str, ...]
    severities: tuple[str, ...]
    sample: str
    suggestion: PatternSuggestion
    repo: str = ""
    rounds: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        masked = mask_secrets(self.sample)
        if masked != self.sample:
            object.__setattr__(self, "sample", masked)

    @property
    def pattern_id(self) -> str:
        """Stable id of this repo's pattern, used by the promotion registry."""
        digest = hashlib.sha256(f"{self.category}\0{self.key}".encode()).hexdigest()[:8]
        return f"{self.repo}:{self.category}:{digest}"

    def to_document(self) -> dict[str, object]:
        return {
            "id": self.pattern_id,
            "repo": self.repo,
            "category": self.category,
            "key": self.key,
            "count": self.count,
            "flows": list(self.flows),
            "rounds": list(self.rounds),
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
    ignored_noise: int = 0
    hidden_resolved: int = 0
    rejected: tuple[tuple[str, RegistryEntry], ...] = ()

    def to_document(self) -> dict[str, object]:
        doc: dict[str, object] = {
            "total_findings": self.total_findings,
            "min_count": self.min_count,
            "ignored_noise": self.ignored_noise,
            "hidden_resolved": self.hidden_resolved,
            "patterns": [pattern.to_document() for pattern in self.patterns],
        }
        if self.rejected:
            doc["rejected"] = [
                {
                    "id": pattern_id,
                    "target": entry.target,
                    "reasons": list(entry.rejection_reasons),
                    **(
                        {"evidence": entry.evidence.to_document()}
                        if entry.evidence is not None
                        else {}
                    ),
                }
                for pattern_id, entry in self.rejected
            ]
        return doc


@dataclass(slots=True)
class _Group:
    repo: str
    category: str
    key: str
    flows: set[str] = field(default_factory=set[str])
    rounds: set[str] = field(default_factory=set[str])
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
    everything = sorted(findings, key=_finding_sort_key)
    ordered = [finding for finding in everything if not is_noise(finding)]
    groups: dict[tuple[str, str, str], _Group] = {}
    for finding in ordered:
        text = mask_secrets(finding.text).strip()
        category, key = _classify(text)
        repo = repo_of_flow(mask_secrets(finding.flow))
        group = groups.setdefault((repo, category, key), _Group(repo, category, key))
        if group.count == 0:
            group.sample = _sample(text)
        group.count += 1
        masked_flow = mask_secrets(finding.flow)
        group.flows.add(masked_flow)
        group.rounds.add(f"{masked_flow}:{mask_secrets(finding.round_name)}")
        group.severities.add(_severity_of(finding.severity))
    patterns = [
        DrainPattern(
            repo=group.repo,
            category=group.category,
            key=mask_secrets(group.key),
            count=group.count,
            flows=tuple(sorted(group.flows)),
            severities=tuple(sorted(group.severities)),
            sample=mask_secrets(group.sample),
            suggestion=_suggestion(group.category),
            rounds=tuple(sorted(group.rounds)),
        )
        for group in groups.values()
        if group.count >= min_count
    ]
    patterns.sort(key=lambda pattern: (pattern.repo, -pattern.count, pattern.key, pattern.category))
    return DrainPatternsReport(
        total_findings=len(ordered),
        min_count=min_count,
        patterns=tuple(patterns),
        ignored_noise=len(everything) - len(ordered),
    )


@dataclass(frozen=True, slots=True)
class EvidenceCheck:
    """Executable proof that a promoted check catches the bug and passes on fixed code."""

    command: str
    failed_without_fix: bool
    passed_with_fix: bool
    deterministic: bool = True
    baseline_false_positives: int = 0
    exit_code_without_fix: int | None = None
    exit_code_with_fix: int | None = None

    def to_document(self) -> dict[str, object]:
        doc: dict[str, object] = {
            "command": mask_secrets(self.command),
            "deterministic": self.deterministic,
            "failed_without_fix": self.failed_without_fix,
            "passed_with_fix": self.passed_with_fix,
            "baseline_false_positives": self.baseline_false_positives,
        }
        if self.exit_code_without_fix is not None:
            doc["exit_code_without_fix"] = self.exit_code_without_fix
        if self.exit_code_with_fix is not None:
            doc["exit_code_with_fix"] = self.exit_code_with_fix
        return doc


@dataclass(frozen=True, slots=True)
class AdmissionCriteria:
    """Explicit admission gate for turning a repeated drain finding into code."""

    min_occurrences: int = DEFAULT_MIN_COUNT
    min_rounds: int = DEFAULT_MIN_ROUNDS
    require_deterministic: bool = True
    max_baseline_false_positives: int = 0
    require_executable_evidence: bool = True


DEFAULT_ADMISSION_CRITERIA = AdmissionCriteria()


@dataclass(frozen=True, slots=True)
class AdmissionDecision:
    """Whether a pattern is admitted to become a rule/check in code, with reasons."""

    admitted: bool
    reasons: tuple[str, ...] = ()

    def to_document(self) -> dict[str, object]:
        return {"admitted": self.admitted, "reasons": list(self.reasons)}


def parse_evidence(raw: object) -> EvidenceCheck | None:
    """Parse an EvidenceCheck from a decoded JSON mapping, or None if invalid."""
    if not isinstance(raw, dict):
        return None
    data = cast("dict[str, object]", raw)
    cmd = data.get("command")
    failed = data.get("failed_without_fix")
    passed = data.get("passed_with_fix")
    if not isinstance(cmd, str) or not isinstance(failed, bool) or not isinstance(passed, bool):
        return None
    det = data.get("deterministic", True)
    if not isinstance(det, bool):
        return None
    fp = data.get("baseline_false_positives", 0)
    if isinstance(fp, bool) or not isinstance(fp, int) or fp < 0:
        return None
    ec_without = data.get("exit_code_without_fix")
    ec_with = data.get("exit_code_with_fix")
    return EvidenceCheck(
        command=mask_secrets(cmd.strip()),
        failed_without_fix=failed,
        passed_with_fix=passed,
        deterministic=det,
        baseline_false_positives=fp,
        exit_code_without_fix=(
            ec_without if isinstance(ec_without, int) and not isinstance(ec_without, bool) else None
        ),
        exit_code_with_fix=(
            ec_with if isinstance(ec_with, int) and not isinstance(ec_with, bool) else None
        ),
    )


def evaluate_admission(
    evidence: EvidenceCheck | None,
    *,
    criteria: AdmissionCriteria = DEFAULT_ADMISSION_CRITERIA,
    pattern: DrainPattern | None = None,
) -> AdmissionDecision:
    """Evaluate whether a drain pattern satisfies the executable-evidence admission gate."""
    reasons: list[str] = []
    if pattern is not None:
        if pattern.count < criteria.min_occurrences:
            reasons.append(
                f"occurrences ({pattern.count}) below minimum ({criteria.min_occurrences})"
            )
        distinct_rounds = len(pattern.rounds) if pattern.rounds else len(pattern.flows)
        if distinct_rounds < criteria.min_rounds:
            reasons.append(
                f"distinct rounds/flows ({distinct_rounds}) below minimum ({criteria.min_rounds})"
            )
    if criteria.require_executable_evidence:
        if evidence is None or not evidence.command.strip():
            reasons.append(
                "missing executable evidence check (provide --evidence-cmd with "
                "--without-fix-dir/--with-fix-dir or --evidence-json)"
            )
        else:
            if criteria.require_deterministic and not evidence.deterministic:
                reasons.append("evidence check is not deterministic")
            if not evidence.failed_without_fix:
                reasons.append("evidence check did not fail on code without the fix")
            if not evidence.passed_with_fix:
                reasons.append("evidence check did not pass on code with the fix")
            if evidence.baseline_false_positives > criteria.max_baseline_false_positives:
                reasons.append(
                    f"baseline false positives ({evidence.baseline_false_positives}) "
                    f"exceed limit ({criteria.max_baseline_false_positives})"
                )
    return AdmissionDecision(admitted=not reasons, reasons=tuple(reasons))


@dataclass(frozen=True, slots=True)
class RegistryEntry:
    """A pattern marked promoted (with executable evidence), dismissed, or rejected."""

    status: RegistryStatus
    target: str | None = None
    evidence: EvidenceCheck | None = None
    rejection_reasons: tuple[str, ...] = ()


type Registry = dict[str, RegistryEntry]


def parse_registry(text: str) -> Registry:
    """Read the registry document; unreadable or malformed entries are ignored."""
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    entries: object = (
        cast("dict[str, object]", data).get("patterns") if isinstance(data, dict) else None
    )
    if not isinstance(entries, dict):
        return {}
    registry: Registry = {}
    for pattern_id, raw_entry in cast("dict[object, object]", entries).items():
        if not isinstance(pattern_id, str) or not isinstance(raw_entry, dict):
            continue
        entry = cast("dict[str, object]", raw_entry)
        status = entry.get("status")
        target = entry.get("target")
        kept_target = target if isinstance(target, str) else None
        evidence = parse_evidence(entry.get("evidence"))
        raw_reasons = entry.get("rejection_reasons")
        reasons = (
            tuple(r for r in cast("list[object]", raw_reasons) if isinstance(r, str))
            if isinstance(raw_reasons, list)
            else ()
        )
        if status == "promoted":
            registry[pattern_id] = RegistryEntry(
                status="promoted", target=kept_target, evidence=evidence
            )
        elif status == "dismissed":
            registry[pattern_id] = RegistryEntry(status="dismissed", target=kept_target)
        elif status == "rejected":
            registry[pattern_id] = RegistryEntry(
                status="rejected",
                target=kept_target,
                evidence=evidence,
                rejection_reasons=reasons,
            )
    return registry


def render_registry(registry: Registry) -> str:
    """The registry document, sorted by pattern id."""
    patterns: dict[str, dict[str, object]] = {}
    for pattern_id, entry in sorted(registry.items()):
        row: dict[str, object] = {"status": entry.status}
        if entry.target:
            row["target"] = entry.target
        if entry.evidence is not None:
            row["evidence"] = entry.evidence.to_document()
        if entry.rejection_reasons:
            row["rejection_reasons"] = list(entry.rejection_reasons)
        patterns[pattern_id] = row
    return json.dumps({"version": 1, "patterns": patterns}, indent=1, ensure_ascii=False) + "\n"


def hide_resolved(
    report: DrainPatternsReport, registry: Registry, *, include_resolved: bool = False
) -> DrainPatternsReport:
    """Drop promoted/dismissed patterns unless asked to keep them; attach rejected entries."""
    rejected = tuple(
        (pid, entry) for pid, entry in sorted(registry.items()) if entry.status == "rejected"
    )
    if include_resolved:
        return replace(report, rejected=rejected)
    resolved_ids = {
        pid for pid, entry in registry.items() if entry.status in {"promoted", "dismissed"}
    }
    kept = tuple(pattern for pattern in report.patterns if pattern.pattern_id not in resolved_ids)
    return replace(
        report,
        patterns=kept,
        hidden_resolved=len(report.patterns) - len(kept),
        rejected=rejected,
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

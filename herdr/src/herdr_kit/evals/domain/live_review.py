"""Pure domain models and robust JSON parser for live code-review evaluation runs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from herdr_kit.evals.domain.review_case import Verdict

type Severity = Literal["blocker", "major", "minor"]

DEFAULT_MAX_DIFF_CHARS = 24_000
_VALID_SEVERITIES = frozenset({"blocker", "major", "minor"})


class LiveReviewParseError(ValueError):
    """The live reviewer did not return a parseable structured review JSON object."""


@dataclass(frozen=True, slots=True)
class StructuredFinding:
    severity: Severity
    file: str
    line: int | None
    title: str
    diagnosis: str
    suggested_fix: str

    def to_finding_line(self) -> str:
        loc = f"{self.file}:{self.line}" if self.line is not None else self.file
        parts = [f"{loc} [{self.severity}] {self.title}"]
        if self.diagnosis:
            parts.append(f"— {self.diagnosis}")
        if self.suggested_fix:
            parts.append(f"| fix: {self.suggested_fix}")
        return " ".join(parts)

    def to_document(self) -> dict[str, object]:
        return {
            "severity": self.severity,
            "file": self.file,
            "line": self.line,
            "title": self.title,
            "diagnosis": self.diagnosis,
            "suggested_fix": self.suggested_fix,
        }


@dataclass(frozen=True, slots=True)
class LiveReviewOutput:
    verdict: Verdict
    findings: tuple[StructuredFinding, ...]
    duration_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    summary: str = ""

    @property
    def finding_lines(self) -> tuple[str, ...]:
        return tuple(f.to_finding_line() for f in self.findings)


def truncate_diff_for_review(
    diff_text: str, *, max_chars: int = DEFAULT_MAX_DIFF_CHARS
) -> tuple[str, bool]:
    """Cap diff size cleanly on a line boundary so large diffs do not stall or time out."""
    if max_chars < 1 or len(diff_text) <= max_chars:
        return diff_text, False
    total = len(diff_text)
    notice_budget = 140
    budget = max(1, max_chars - notice_budget)
    cut = diff_text.rfind("\n", 0, budget)
    prefix = diff_text[: cut if cut > 0 else budget]
    omitted = total - len(prefix)
    notice = (
        f"\n... [diff truncated for review: showed {len(prefix)} of {total} chars; "
        f"omitted {omitted} chars]"
    )
    return prefix + notice, True


def extract_json_object(text: str) -> dict[str, object]:
    """Extract the most likely review JSON object even when surrounded by prose or fences."""
    decoder = json.JSONDecoder()
    candidates: list[dict[str, object]] = []
    idx = 0
    length = len(text)
    while idx < length:
        brace = text.find("{", idx)
        if brace < 0:
            break
        try:
            obj, end = decoder.raw_decode(text, brace)
        except json.JSONDecodeError:
            idx = brace + 1
            continue
        if isinstance(obj, dict):
            candidates.append(cast("dict[str, object]", obj))
        idx = max(brace + 1, end)
    if not candidates:
        raise LiveReviewParseError("reviewer response contained no valid JSON object")
    for cand in reversed(candidates):
        if "verdict" in cand or "findings" in cand:
            return cand
    return candidates[-1]


def _parse_severity(raw: object) -> Severity:
    val = str(raw or "major").strip().lower()
    if val in _VALID_SEVERITIES:
        return cast("Severity", val)
    if val in {"critical", "high", "error"}:
        return "blocker"
    if val in {"medium", "warning", "warn"}:
        return "major"
    return "minor"


def _parse_line(raw: object) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw >= 1 else None
    if isinstance(raw, str):
        digits = raw.strip().split("-", 1)[0].strip()
        if digits.isdigit():
            num = int(digits)
            return num if num >= 1 else None
    return None


def _parse_finding_item(item: object) -> StructuredFinding | None:
    if not isinstance(item, dict):
        return None
    row = cast("dict[str, object]", item)
    file_raw = row.get("file") or row.get("path") or ""
    file_str = str(file_raw).strip()
    title = str(row.get("title") or row.get("message") or "").strip()
    diagnosis = str(
        row.get("diagnosis") or row.get("root_cause") or row.get("reason") or ""
    ).strip()
    suggested_fix = str(row.get("suggested_fix") or row.get("fix") or "").strip()
    if not file_str and not title and not diagnosis:
        return None
    return StructuredFinding(
        severity=_parse_severity(row.get("severity")),
        file=file_str or "unknown",
        line=_parse_line(row.get("line") if "line" in row else row.get("start_line")),
        title=title or diagnosis[:80] or "finding",
        diagnosis=diagnosis,
        suggested_fix=suggested_fix,
    )


def parse_live_review_json(text: str) -> tuple[Verdict, tuple[StructuredFinding, ...], str]:
    """Parse a live reviewer response into ``(verdict, findings, summary)``."""
    doc = extract_json_object(text)
    raw_findings = doc.get("findings")
    findings: list[StructuredFinding] = []
    if isinstance(raw_findings, list):
        for item in cast("list[object]", raw_findings):
            parsed = _parse_finding_item(item)
            if parsed is not None:
                findings.append(parsed)
    elif raw_findings is not None:
        raise LiveReviewParseError("findings field must be a JSON list")

    verdict_raw = str(doc.get("verdict", "")).strip().lower()
    verdict: Verdict
    if verdict_raw in {"pass", "fail"}:
        verdict = cast("Verdict", verdict_raw)
    elif "verdict" not in doc and isinstance(raw_findings, list):
        has_blocking = any(f.severity in {"blocker", "major"} for f in findings)
        verdict = "fail" if has_blocking else "pass"
    else:
        raise LiveReviewParseError(f"invalid or missing verdict: {doc.get('verdict')!r}")

    summary = str(doc.get("summary") or doc.get("reason") or "").strip()
    return verdict, tuple(findings), summary

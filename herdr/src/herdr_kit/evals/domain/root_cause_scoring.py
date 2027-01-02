"""Pure root-cause scoring for review evaluations.

Scores reviewer findings at the *root-cause* level instead of per-comment:
- Five findings pointing to the same root cause count as one true positive.
- Repeated noise findings on the same file/region or with the same normalized message
  collapse into one false-positive group.
- Clean PRs (``label.verdict == "pass"`` with no root causes) measure false-positive rate.
- Diagnosis accuracy and suggested-fix validity are tracked separately when the judge
  supplies them.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from herdr_kit.evals.domain.review_case import LineSpan, RootCause, Split
    from herdr_kit.evals.domain.scoring import CaseResult, Ratio

DEFAULT_LINE_TOLERANCE = 10

_FILE_LINE_RE = re.compile(
    r"(?<![A-Za-z0-9_/:])"
    r"(?P<file>(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,10})"
    r"(?::(?P<start>\d+)(?:-(?P<end>\d+))?"
    r"|\s*\(lines?\s*(?P<pstart>\d+)(?:\s*-\s*(?P<pend>\d+))?\))",
)
_FILE_ONLY_RE = re.compile(
    r"(?<![A-Za-z0-9_/:])"
    r"(?P<file>(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,10})"
    r"(?![A-Za-z0-9_/-])"
)
_WHITESPACE_RE = re.compile(r"\s+")
_DIGITS_RE = re.compile(r"\b\d+\b")


@dataclass(frozen=True, slots=True)
class ParsedFinding:
    raw: str
    file: str | None
    start_line: int | None
    end_line: int | None
    normalized_text: str


@dataclass(frozen=True, slots=True)
class FalsePositiveGroup:
    key: str
    file: str | None
    start_line: int | None
    end_line: int | None
    findings: tuple[str, ...]

    def to_document(self) -> dict[str, object]:
        return {
            "key": self.key,
            "file": self.file,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "count": len(self.findings),
        }


@dataclass(frozen=True, slots=True)
class CaseRootCauseScore:
    case_id: str
    split: Split
    is_clean_pr: bool
    total_root_causes: int
    matched_root_cause_ids: tuple[str, ...]
    missed_root_cause_ids: tuple[str, ...]
    false_positive_groups: tuple[FalsePositiveGroup, ...]
    diagnosis_correct: bool | None = None
    suggested_fix_valid: bool | None = None

    def to_document(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "split": self.split,
            "is_clean_pr": self.is_clean_pr,
            "total_root_causes": self.total_root_causes,
            "matched_root_causes": list(self.matched_root_cause_ids),
            "missed_root_causes": list(self.missed_root_cause_ids),
            "fp_groups": [g.to_document() for g in self.false_positive_groups],
            "diagnosis_correct": self.diagnosis_correct,
            "suggested_fix_valid": self.suggested_fix_valid,
        }


@dataclass(frozen=True, slots=True)
class RootCauseMetrics:
    cases: int
    bug_cases: int
    clean_cases: int
    recall: Ratio
    precision: Ratio
    clean_pr_fp_groups: int
    clean_prs_with_fp: int
    diagnosis_correct: Ratio
    suggested_fix_valid: Ratio
    case_scores: tuple[CaseRootCauseScore, ...]
    errored_cases: int = 0
    timed_out_cases: int = 0

    @property
    def fp_per_clean_pr(self) -> float | None:
        if self.clean_cases == 0:
            return None
        return round(self.clean_pr_fp_groups / self.clean_cases, 4)

    def to_document(self) -> dict[str, object]:
        return {
            "cases": self.cases,
            "bug_cases": self.bug_cases,
            "clean_cases": self.clean_cases,
            "recall": self.recall.to_document(),
            "precision": self.precision.to_document(),
            "clean_pr_fp_groups": self.clean_pr_fp_groups,
            "clean_prs_with_fp": self.clean_prs_with_fp,
            "fp_per_clean_pr": self.fp_per_clean_pr,
            "diagnosis_correct": self.diagnosis_correct.to_document(),
            "suggested_fix_valid": self.suggested_fix_valid.to_document(),
            "errored_cases": self.errored_cases,
            "timed_out_cases": self.timed_out_cases,
            "case_scores": [s.to_document() for s in self.case_scores],
        }


def normalize_path(path: str) -> str:
    cleaned = path.strip().replace("\\", "/")
    for prefix in ("./", "a/", "b/"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    return cleaned.lstrip("/")


def _normalize_message(raw: str, matched_span: tuple[int, int] | None) -> str:
    text = raw
    if matched_span is not None:
        start, end = matched_span
        text = f"{raw[:start]} {raw[end:]}"
    text = _DIGITS_RE.sub("#", text.lower())
    text = re.sub(r"[^a-z0-9# ]+", " ", text)
    return _WHITESPACE_RE.sub(" ", text).strip()[:160]


def parse_finding(raw: str) -> ParsedFinding:
    """Extract optional ``file:line[-end]`` location and a normalized message key."""
    match = _FILE_LINE_RE.search(raw)
    if match is not None:
        file_path = normalize_path(match.group("file"))
        start_s = match.group("start") or match.group("pstart")
        end_s = match.group("end") or match.group("pend")
        start = int(start_s) if start_s is not None else None
        end = int(end_s) if end_s is not None else start
        if start is not None and end is not None and end < start:
            start, end = end, start
        return ParsedFinding(
            raw=raw,
            file=file_path,
            start_line=start,
            end_line=end,
            normalized_text=_normalize_message(raw, match.span()),
        )
    file_only = _FILE_ONLY_RE.search(raw)
    if file_only is not None:
        return ParsedFinding(
            raw=raw,
            file=normalize_path(file_only.group("file")),
            start_line=None,
            end_line=None,
            normalized_text=_normalize_message(raw, file_only.span()),
        )
    return ParsedFinding(
        raw=raw,
        file=None,
        start_line=None,
        end_line=None,
        normalized_text=_normalize_message(raw, None),
    )


def _files_match(finding_file: str, span_file: str) -> bool:
    f_norm = normalize_path(finding_file)
    s_norm = normalize_path(span_file)
    return f_norm == s_norm or s_norm.endswith("/" + f_norm) or f_norm.endswith("/" + s_norm)


def _matches_span(finding: ParsedFinding, span: LineSpan, tolerance: int) -> bool:
    if finding.file is None or not _files_match(finding.file, span.file):
        return False
    if finding.start_line is None:
        return True
    f_start = finding.start_line
    f_end = finding.end_line if finding.end_line is not None else f_start
    return f_start <= span.end_line + tolerance and f_end >= max(1, span.start_line - tolerance)


def _matches_root_cause(finding: ParsedFinding, cause: RootCause, tolerance: int) -> bool:
    return any(_matches_span(finding, span, tolerance) for span in cause.spans)


def _group_false_positives(
    findings: Sequence[ParsedFinding], *, tolerance: int
) -> tuple[FalsePositiveGroup, ...]:
    """Cluster unmatched findings so repeated noise counts once per root noise cluster."""
    clusters: list[tuple[str | None, int | None, int | None, str, list[str]]] = []
    for item in findings:
        placed = False
        for idx, (c_file, c_start, c_end, c_msg, raws) in enumerate(clusters):
            same_region = (
                item.file is not None
                and c_file is not None
                and _files_match(item.file, c_file)
                and (
                    item.start_line is None
                    or c_start is None
                    or c_end is None
                    or (
                        item.start_line <= c_end + tolerance
                        and (item.end_line or item.start_line) >= max(1, c_start - tolerance)
                    )
                )
            )
            same_msg = bool(item.normalized_text) and item.normalized_text == c_msg
            if same_region or same_msg:
                new_start = c_start
                new_end = c_end
                if item.start_line is not None:
                    new_start = (
                        item.start_line if c_start is None else min(c_start, item.start_line)
                    )
                    i_end = item.end_line if item.end_line is not None else item.start_line
                    new_end = i_end if c_end is None else max(c_end, i_end)
                raws.append(item.raw)
                clusters[idx] = (c_file or item.file, new_start, new_end, c_msg, raws)
                placed = True
                break
        if not placed:
            clusters.append(
                (item.file, item.start_line, item.end_line, item.normalized_text, [item.raw])
            )

    groups: list[FalsePositiveGroup] = []
    for idx, (c_file, c_start, c_end, c_msg, raws) in enumerate(clusters, start=1):
        if c_file is not None and c_start is not None:
            key = f"{c_file}:{c_start}"
        elif c_file is not None:
            key = c_file
        else:
            digest = hashlib.sha256(c_msg.encode("utf-8")).hexdigest()[:8]
            key = f"msg-{idx}-{digest}"
        groups.append(
            FalsePositiveGroup(
                key=key,
                file=c_file,
                start_line=c_start,
                end_line=c_end,
                findings=tuple(raws),
            )
        )
    return tuple(groups)


def _majority_bool(values: Sequence[bool | None]) -> bool | None:
    known = [v for v in values if v is not None]
    if not known:
        return None
    trues = sum(known)
    falses = len(known) - trues
    if trues == falses:
        return None
    return trues > falses


def _extract_findings(result: CaseResult) -> tuple[str, ...]:
    run_findings: list[str] = []
    seen: set[str] = set()
    for run in result.runs:
        for item in run.findings:
            if item not in seen:
                seen.add(item)
                run_findings.append(item)
    if run_findings:
        return tuple(run_findings)
    return result.case.review.findings


def score_case_root_causes(
    result: CaseResult, *, line_tolerance: int = DEFAULT_LINE_TOLERANCE
) -> CaseRootCauseScore:
    case = result.case
    raw_findings = _extract_findings(result)
    parsed = [parse_finding(f) for f in raw_findings]

    matched_ids: list[str] = []
    matched_set: set[str] = set()
    unmatched: list[ParsedFinding] = []

    for finding in parsed:
        hit_any = False
        for cause in case.root_causes:
            if _matches_root_cause(finding, cause, line_tolerance):
                hit_any = True
                if cause.id not in matched_set:
                    matched_set.add(cause.id)
                    matched_ids.append(cause.id)
        if not hit_any:
            unmatched.append(finding)

    missed_ids = tuple(cause.id for cause in case.root_causes if cause.id not in matched_set)
    fp_groups = _group_false_positives(unmatched, tolerance=line_tolerance)
    is_clean = case.label.verdict == "pass" and not case.root_causes

    diagnosis = _majority_bool([run.diagnosis_correct for run in result.runs])
    fix_valid = _majority_bool([run.suggested_fix_valid for run in result.runs])

    return CaseRootCauseScore(
        case_id=case.id,
        split=case.split,
        is_clean_pr=is_clean,
        total_root_causes=len(case.root_causes),
        matched_root_cause_ids=tuple(matched_ids),
        missed_root_cause_ids=missed_ids,
        false_positive_groups=fp_groups,
        diagnosis_correct=diagnosis,
        suggested_fix_valid=fix_valid,
    )


def is_timeout_error(error_message: str) -> bool:
    lower = error_message.lower()
    return "timed out" in lower or "timeout" in lower


def score_root_causes(
    results: Sequence[CaseResult], *, line_tolerance: int = DEFAULT_LINE_TOLERANCE
) -> RootCauseMetrics:
    """Aggregate root-cause recall, precision, clean-PR FP rate, diagnosis and fix grades.

    Cases that failed with errors and produced no valid runs are counted apart in
    ``errored_cases`` / ``timed_out_cases`` rather than dragged into denominators as zeros.
    """
    from herdr_kit.evals.domain.scoring import Ratio  # noqa: PLC0415 (avoid cycle)

    errored_cases = 0
    timed_out_cases = 0
    valid_results: list[CaseResult] = []
    for result in results:
        if result.errors and not result.runs:
            errored_cases += 1
            if any(is_timeout_error(err) for err in result.errors):
                timed_out_cases += 1
            continue
        valid_results.append(result)

    scores = tuple(
        score_case_root_causes(result, line_tolerance=line_tolerance) for result in valid_results
    )
    total_rc = sum(s.total_root_causes for s in scores)
    detected_rc = sum(len(s.matched_root_cause_ids) for s in scores)
    total_fp = sum(len(s.false_positive_groups) for s in scores)
    clean_scores = [s for s in scores if s.is_clean_pr]
    bug_cases = sum(s.total_root_causes > 0 for s in scores)
    clean_fp_groups = sum(len(s.false_positive_groups) for s in clean_scores)
    clean_with_fp = sum(bool(s.false_positive_groups) for s in clean_scores)

    diag_known = [s.diagnosis_correct for s in scores if s.diagnosis_correct is not None]
    fix_known = [s.suggested_fix_valid for s in scores if s.suggested_fix_valid is not None]

    return RootCauseMetrics(
        cases=len(scores),
        bug_cases=bug_cases,
        clean_cases=len(clean_scores),
        recall=Ratio(detected_rc, total_rc),
        precision=Ratio(detected_rc, detected_rc + total_fp),
        clean_pr_fp_groups=clean_fp_groups,
        clean_prs_with_fp=clean_with_fp,
        diagnosis_correct=Ratio(sum(diag_known), len(diag_known)),
        suggested_fix_valid=Ratio(sum(fix_known), len(fix_known)),
        case_scores=scores,
        errored_cases=errored_cases,
        timed_out_cases=timed_out_cases,
    )

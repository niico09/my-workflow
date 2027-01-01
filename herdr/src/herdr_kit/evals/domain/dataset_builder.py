"""Pure domain logic for building review-eval datasets from real bug-fix PRs and clean PRs."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

    from herdr_kit.evals.domain.review_case import ReviewCase, Source, Split

type FixKind = Literal["fix", "revert"]

_REVERT_RE = re.compile(r"^(?:[A-Z]+-\d+\s*[:\-]\s*)?(?:revert\b|revert\(|revert:)", re.IGNORECASE)
_CONVENTIONAL_FIX_RE = re.compile(
    r"^(?:[A-Z]+-\d+\s*[:\-]\s*)?(?:fix|bugfix|hotfix)(?:\([^)]*\))?!?:", re.IGNORECASE
)
_NON_FIX_CONVENTIONAL_RE = re.compile(
    r"^(?:[A-Z]+-\d+\s*[:\-]\s*)?(?:feat|chore|docs|style|refactor|perf|test|ci|build|release)"
    r"(?:\([^)]*\))?!?:",
    re.IGNORECASE,
)
_FIX_WORD_RE = re.compile(
    r"\b(?:fix(?:es|ed)?|bugfix|hotfix|falso positivo|arregl[ao]|corrig[eo]|regression)\b",
    re.IGNORECASE,
)
_FIXES_REF_RE = re.compile(r"\b(?:fix(?:es|ed)?|resolves?)\s+#\d+\b", re.IGNORECASE)
_NOISE_TITLE_RE = re.compile(
    r"^(?:\[deploy\b|release:|chore\(deps(?:-dev)?\):|bump\s+|merge\s+branch\b)",
    re.IGNORECASE,
)
_NOISE_LABELS = frozenset({"dependencies", "dependabot", "release", "deploy"})
_FIX_LABELS = frozenset({"bug", "fix", "bugfix", "hotfix"})
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True, slots=True)
class MergedPR:
    number: int
    title: str
    body: str
    labels: tuple[str, ...]
    merge_commit: str | None
    merged_at: str
    url: str = ""
    author: str = ""
    additions: int = 0
    deletions: int = 0
    changed_files: int = 0

    @property
    def churn(self) -> int:
        return self.additions + self.deletions


@dataclass(frozen=True, slots=True)
class DiffHunk:
    file: str
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    blame_start: int
    blame_end: int


@dataclass(frozen=True, slots=True)
class BlameHit:
    file: str
    line: int
    commit_sha: str


@dataclass(frozen=True, slots=True)
class DatasetBuildConfig:
    repo: str
    since: str | None = None
    limit: int = 60
    clean_ratio: float = 1.0
    holdout: float = 0.2
    max_diff_bytes: int = 65_536
    clean_window_days: int = 30
    role: str = "review"
    skill: str = "review-correctness"
    source: Source = "other-org"


@dataclass(frozen=True, slots=True)
class DatasetBuildStats:
    repo: str
    scanned_prs: int
    fix_prs_found: int
    bug_cases: int
    clean_cases: int
    work_split: int
    holdout_split: int
    discarded: dict[str, int] = field(default_factory=dict[str, int])

    def to_document(self) -> dict[str, object]:
        return {
            "repo": self.repo,
            "scanned_prs": self.scanned_prs,
            "fix_prs_found": self.fix_prs_found,
            "bug_cases": self.bug_cases,
            "clean_cases": self.clean_cases,
            "total_cases": self.bug_cases + self.clean_cases,
            "work_split": self.work_split,
            "holdout_split": self.holdout_split,
            "discarded": dict(sorted(self.discarded.items())),
        }


@dataclass(frozen=True, slots=True)
class BuildDatasetResult:
    cases: tuple[ReviewCase, ...]
    stats: DatasetBuildStats


def is_noise_pr(pr: MergedPR) -> bool:
    """Dependency bumps, release/deploy PRs and bot merges do not make good review cases."""
    lower_labels = {label.lower() for label in pr.labels}
    if lower_labels & _NOISE_LABELS:
        return True
    if pr.author.lower() in {"dependabot[bot]", "renovate[bot]", "app/dependabot"}:
        return True
    return _NOISE_TITLE_RE.search(pr.title.strip()) is not None


def is_fix_or_revert_pr(pr: MergedPR) -> FixKind | None:
    """Classify whether a merged PR is a bug fix or revert."""
    if is_noise_pr(pr):
        return None
    title = pr.title.strip()
    lower_labels = {label.lower() for label in pr.labels}
    if "revert" in lower_labels or _REVERT_RE.search(title):
        return "revert"
    if _CONVENTIONAL_FIX_RE.search(title) or bool(lower_labels & _FIX_LABELS):
        return "fix"
    if _NON_FIX_CONVENTIONAL_RE.search(title):
        return None
    is_body_fix = bool(_FIXES_REF_RE.search(pr.body) and _FIX_WORD_RE.search(pr.body))
    return "fix" if (_FIX_WORD_RE.search(title) or is_body_fix) else None


def _strip_diff_prefix(path: str) -> str:
    cleaned = path.strip()
    if cleaned.startswith(("a/", "b/")):
        return cleaned[2:]
    return cleaned


def parse_unified_diff_hunks(diff_text: str) -> list[DiffHunk]:
    """Extract changed files and pre-fix line ranges to blame from a unified diff."""
    hunks: list[DiffHunk] = []
    old_file: str | None = None
    current_file: str | None = None
    lines = diff_text.splitlines()
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if line.startswith("--- "):
            raw_old = line[4:].split("\t", 1)[0].strip()
            old_file = None if raw_old == "/dev/null" else _strip_diff_prefix(raw_old)
            idx += 1
            continue
        if line.startswith("+++ "):
            raw_new = line[4:].split("\t", 1)[0].strip()
            new_file = None if raw_new == "/dev/null" else _strip_diff_prefix(raw_new)
            current_file = old_file if old_file is not None else new_file
            idx += 1
            continue
        match = _HUNK_RE.match(line)
        if match is not None and old_file is not None and current_file is not None:
            old_start = int(match.group(1))
            old_count = int(match.group(2)) if match.group(2) is not None else 1
            new_start = int(match.group(3))
            new_count = int(match.group(4)) if match.group(4) is not None else 1
            # Scan hunk body to pin blame to actually removed lines when present.
            old_line = old_start
            removed_lines: list[int] = []
            idx += 1
            while idx < len(lines):
                body_line = lines[idx]
                if body_line.startswith(("diff --git ", "--- ", "+++ ", "@@ ")):
                    break
                if body_line.startswith("-") and not body_line.startswith("---"):
                    removed_lines.append(old_line)
                    old_line += 1
                elif body_line.startswith(" "):
                    old_line += 1
                idx += 1
            if removed_lines:
                b_start, b_end = min(removed_lines), max(removed_lines)
            elif old_count > 0:
                b_start = max(1, old_start)
                b_end = max(b_start, old_start + old_count - 1)
            else:
                b_start = max(1, old_start)
                b_end = b_start
            hunks.append(
                DiffHunk(
                    file=current_file,
                    old_start=max(1, old_start),
                    old_count=old_count,
                    new_start=max(1, new_start),
                    new_count=new_count,
                    blame_start=b_start,
                    blame_end=b_end,
                )
            )
            continue
        idx += 1
    return hunks


def pick_introducing_commit(
    hits: Sequence[BlameHit], *, fix_commit: str
) -> tuple[str | None, str | None]:
    """Pick the dominant introducing commit from blame hits, or return a discard reason."""
    valid = [
        hit.commit_sha
        for hit in hits
        if hit.commit_sha
        and not hit.commit_sha.startswith("0000000")
        and hit.commit_sha != fix_commit
    ]
    if not valid:
        return None, "no_blame_hits"
    counts = Counter(valid).most_common()
    top_sha, top_count = counts[0]
    if len(counts) > 1 and counts[1][1] == top_count:
        return None, "ambiguous_blame"
    if top_count / len(valid) < 0.5:  # noqa: PLR2004 (require majority vote)
        return None, "ambiguous_blame"
    return top_sha, None


def assign_split(case_id: str, holdout_ratio: float = 0.2) -> Split:
    """Deterministic train (work) / holdout split from a stable SHA-256 hash of ``case_id``."""
    if holdout_ratio <= 0.0:
        return "work"
    if holdout_ratio >= 1.0:
        return "holdout"
    digest = hashlib.sha256(case_id.encode("utf-8")).digest()
    bucket = int.from_bytes(digest[:4], "big") / 0x1_0000_0000
    return "holdout" if bucket < holdout_ratio else "work"


def make_case_id(repo: str, pr_number: int) -> str:
    """Build a schema-valid case id (``^[a-z0-9][a-z0-9-]{0,63}$``)."""
    repo_name = repo.rsplit("/", 1)[-1].lower()
    slug = _SLUG_RE.sub("-", repo_name).strip("-") or "repo"
    suffix = f"-pr-{pr_number}"
    max_slug = 64 - len(suffix)
    return f"{slug[:max_slug].rstrip('-')}{suffix}"


def parse_iso_timestamp(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def is_touched_by_later_fix(
    candidate: MergedPR,
    candidate_files: frozenset[str],
    later_fixes: Sequence[tuple[MergedPR, frozenset[str]]],
    *,
    window_days: int,
) -> bool:
    """True when any later fix within ``window_days`` touches one of ``candidate_files``."""
    if not candidate_files:
        return False
    cand_dt = parse_iso_timestamp(candidate.merged_at)
    window = timedelta(days=window_days)
    for fix_pr, fix_files in later_fixes:
        if fix_pr.number == candidate.number:
            continue
        if not (candidate_files & fix_files):
            continue
        fix_dt = parse_iso_timestamp(fix_pr.merged_at)
        if cand_dt is None or fix_dt is None:
            if fix_pr.number > candidate.number:
                return True
            continue
        if fix_dt >= cand_dt and (fix_dt - cand_dt) <= window:
            return True
    return False


def comparable_churn_bounds(bug_churns: Sequence[int]) -> tuple[int, int] | None:
    """Size band around bug PR churn so clean PRs stay comparable in size."""
    positive = [c for c in bug_churns if c > 0]
    if not positive:
        return None
    low = max(1, int(min(positive) * 0.25))
    high = max(50, int(max(positive) * 2.5))
    return low, high


_LOCKFILE_NAMES = frozenset(
    {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "uv.lock", "Cargo.lock", "poetry.lock"}
)


def strip_lockfile_diffs(diff_text: str) -> str:
    """Drop lockfile sections from a unified diff so size caps reflect reviewable code."""
    kept: list[str] = []
    skip = False
    for line in diff_text.splitlines(keepends=True):
        if line.startswith("diff --git "):
            parts = line.split()
            target = parts[3][2:] if len(parts) >= 4 and parts[3].startswith("b/") else ""  # noqa: PLR2004
            basename = target.rsplit("/", 1)[-1]
            skip = basename in _LOCKFILE_NAMES
        if not skip:
            kept.append(line)
    return "".join(kept)

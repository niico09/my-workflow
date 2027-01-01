"""A review case: one gate's review of one diff, and the verdict it should have given.

Cases live in JSONL files, one case per line. A case records what the gate saw (a diff stat
and an excerpt of the diff), what it said (its verdict and findings) and a label: the verdict
a reviewer *should* have given, why, and the evidence. A label starts ``provisional`` (drafted
from the flow's records) and becomes ``confirmed`` only when the owner checks it; reports
always say which kind they were scored against.

``source`` tells where the case comes from: ``synthetic`` and ``personal`` cases may be
committed; ``other-org`` cases stay in the local, git-ignored golden set.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

SCHEMA_VERSION = 1
type Verdict = Literal["pass", "fail"]
type LabelStatus = Literal["provisional", "confirmed"]
type Source = Literal["synthetic", "personal", "other-org"]
type Split = Literal["work", "holdout"]
PUBLIC_SOURCES = frozenset({"synthetic", "personal"})


class CaseFormatError(ValueError):
    """A cases file that is not valid JSONL of review cases."""


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LineSpan(_Model):
    """One file and inclusive 1-based line range in the reviewed diff."""

    file: str = Field(min_length=1)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


class RootCause(_Model):
    """One ground-truth bug root cause derived from a later fix or revert PR."""

    id: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    spans: tuple[LineSpan, ...] = ()
    fix_pr: int | None = None
    fix_commit: str | None = None
    fix_url: str | None = None


class ReviewInput(_Model):
    diff_stat: str
    diff_excerpt: str
    base: str | None = None
    """The commit the diff is taken against, when it was recovered from a real repository."""
    tree: str | None = None
    """The reviewed candidate tree (the flow's diff hash)."""


class RecordedReview(_Model):
    verdict: Verdict
    findings: tuple[str, ...] = ()


class Label(_Model):
    verdict: Verdict
    why: str = Field(min_length=1)
    evidence: tuple[str, ...] = ()
    label_status: LabelStatus
    notes: dict[str, Verdict] = Field(default_factory=dict[str, Verdict])
    """The owner's own answer to judge questions (question id -> pass/fail), to calibrate it."""


class ReviewCase(_Model):
    schema_version: Literal[1]
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    role: str = Field(pattern=r"^[a-z0-9_-]{1,32}$")
    skill: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    source: Source
    split: Split
    tags: tuple[str, ...] = ()
    reverted: bool | None = None
    """Whether the delivered change was later reverted; ``None`` when nobody checked."""
    repo: str | None = None
    """Repository ``OWNER/REPO`` when mined from real pull requests."""
    pr_number: int | None = None
    """Pull request number of the reviewed diff when mined from a repository."""
    root_causes: tuple[RootCause, ...] = ()
    """Ground-truth root causes (empty for clean PRs or cases without span ground truth)."""
    input: ReviewInput
    review: RecordedReview
    label: Label

    @property
    def recorded_matches_label(self) -> bool:
        return self.review.verdict == self.label.verdict


def parse_cases(text: str) -> list[ReviewCase]:
    """Raises :class:`CaseFormatError` naming the line of the first invalid case."""
    cases: list[ReviewCase] = []
    seen: set[str] = set()
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = ReviewCase.model_validate(json.loads(line))
        except (ValueError, ValidationError) as exc:
            first = str(exc).splitlines()[0][:200]
            raise CaseFormatError(f"line {number}: not a review case ({first})") from exc
        if case.id in seen:
            raise CaseFormatError(f"line {number}: duplicate case id {case.id!r}")
        seen.add(case.id)
        cases.append(case)
    return cases


def dump_cases(cases: Iterable[ReviewCase]) -> str:
    return "".join(case.model_dump_json() + "\n" for case in cases)


def relabel(
    case: ReviewCase,
    verdict: Verdict,
    why: str | None = None,
    notes: Mapping[str, Verdict] | None = None,
) -> ReviewCase:
    """The case with a ``confirmed`` label: the owner's verdict, reason and question notes."""
    label = case.label.model_copy(
        update={
            "verdict": verdict,
            "why": why or case.label.why,
            "label_status": "confirmed",
            "notes": {**case.label.notes, **(notes or {})},
        }
    )
    return case.model_copy(update={"label": label})

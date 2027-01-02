"""Ports the eval use cases depend on."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from herdr_kit.evals.domain.dataset_builder import BlameHit, MergedPR
    from herdr_kit.evals.domain.judge import JudgeQuestion, JudgeVerdict
    from herdr_kit.evals.domain.live_review import LiveReviewOutput
    from herdr_kit.evals.domain.review_case import ReviewCase
    from herdr_kit.evals.domain.scoring import EvalReport

type Redactor = Callable[[str], str]


class LiveReviewerError(RuntimeError):
    """A live review run did not produce a usable structured review."""

    def __init__(self, message: str, *, timed_out: bool = False) -> None:
        super().__init__(message)
        self.timed_out = timed_out


class LiveReviewer(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def model(self) -> str | None: ...

    def review(self, case: ReviewCase, skill: str | None) -> LiveReviewOutput: ...


class JudgeError(RuntimeError):
    """A judge run did not produce a usable answer (timeout, non-zero exit, bad JSON)."""


class CaseStore(Protocol):
    def load(self) -> list[ReviewCase]: ...

    def save(self, cases: list[ReviewCase]) -> None: ...


class Judge(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def model(self) -> str | None: ...

    def judge(
        self, case: ReviewCase, skill: str | None, questions: Sequence[JudgeQuestion]
    ) -> JudgeVerdict: ...


@dataclass(frozen=True, slots=True)
class ExperimentRunSummary:
    """Metadata returned after recording an eval experiment in an external tracker."""

    dataset_name: str
    experiment_name: str
    variant: str
    examples: int

    def to_document(self) -> dict[str, object]:
        return {
            "dataset_name": self.dataset_name,
            "experiment_name": self.experiment_name,
            "variant": self.variant,
            "examples": self.examples,
        }


class ExperimentTracker(Protocol):
    """Optional external experiment logger (e.g. LangSmith); no-op when disabled."""

    def record_experiment(
        self,
        *,
        dataset_name: str,
        experiment_prefix: str,
        variant: str,
        report: EvalReport,
        metadata: Mapping[str, object] | None = None,
    ) -> ExperimentRunSummary | None: ...


class ReviewDatasetSource(Protocol):
    """Read-only source of merged PRs, diffs and git blame for dataset construction."""

    def list_merged_prs(self, repo: str, *, since: str | None, limit: int) -> list[MergedPR]: ...

    def commit_exists_locally(self, commit_sha: str) -> bool: ...

    def parent_commit(self, commit_sha: str) -> str | None: ...

    def get_commit_diff(self, commit_sha: str) -> str | None: ...

    def get_pr_diff(self, repo: str, pr_number: int) -> str | None: ...

    def get_pr_diff_stat(self, repo: str, pr_number: int, commit_sha: str | None) -> str: ...

    def get_pr_files(self, repo: str, pr_number: int, commit_sha: str | None) -> list[str]: ...

    def blame_lines(
        self, commit_sha: str, file_path: str, start_line: int, end_line: int
    ) -> list[BlameHit]: ...

    def find_pr_for_commit(self, repo: str, commit_sha: str) -> MergedPR | None: ...

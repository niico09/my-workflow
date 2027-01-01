"""What the review evals need from the outside world."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from herdr_kit.evals.domain.judge import JudgeQuestion, JudgeVerdict
    from herdr_kit.evals.domain.review_case import ReviewCase
    from herdr_kit.evals.domain.scoring import EvalReport


class CaseStore(Protocol):
    """A cases file: read every case, or replace them all at once."""

    def load(self) -> list[ReviewCase]: ...

    def save(self, cases: list[ReviewCase]) -> None: ...


class JudgeError(Exception):
    """One judge run failed (timeout, no answer, an answer outside the contract)."""


class Judge(Protocol):
    """Answers the pass/fail questions about one recorded review."""

    @property
    def name(self) -> str: ...

    @property
    def model(self) -> str | None: ...

    def judge(
        self, case: ReviewCase, skill: str | None, questions: Sequence[JudgeQuestion]
    ) -> JudgeVerdict:
        """Raises :class:`JudgeError` when this run produced no valid answer."""
        ...


@dataclass(frozen=True, slots=True)
class ExperimentRunSummary:
    """Record of one eval variant uploaded to an external experiment tracker."""

    dataset_name: str
    experiment_name: str
    variant: str
    examples: int
    url: str | None = None

    def to_document(self) -> dict[str, object]:
        return {
            "dataset_name": self.dataset_name,
            "experiment_name": self.experiment_name,
            "variant": self.variant,
            "examples": self.examples,
            "url": self.url,
        }


class ExperimentTracker(Protocol):
    """Optional external tracker for A/B skill eval datasets and experiments."""

    def record_experiment(
        self,
        *,
        dataset_name: str,
        experiment_prefix: str,
        variant: str,
        report: EvalReport,
        metadata: Mapping[str, object] | None = None,
    ) -> ExperimentRunSummary | None:
        """Upload the dataset (if needed) and record ``report``; ``None`` when disabled."""
        ...

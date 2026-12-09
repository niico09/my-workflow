"""What the review evals need from the outside world."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

    from herdr_kit.evals.domain.judge import JudgeQuestion, JudgeVerdict
    from herdr_kit.evals.domain.review_case import ReviewCase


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

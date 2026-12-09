"""Run a review eval: every case of a split, ``runs`` judge runs each, then the scores."""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.evals.application.ports import JudgeError
from herdr_kit.evals.domain.judge import QUESTIONS
from herdr_kit.evals.domain.scoring import CaseResult, EvalReport

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from herdr_kit.evals.application.ports import Judge
    from herdr_kit.evals.domain.judge import JudgeVerdict
    from herdr_kit.evals.domain.review_case import ReviewCase

SPLITS = ("work", "holdout", "all")


class RunReviewEval:
    def __init__(
        self,
        judge: Judge | None,
        *,
        runs: int = 3,
        skills: Callable[[str], str | None] = lambda _skill: None,
        progress: Callable[[str], None] = lambda _line: None,
    ) -> None:
        if runs < 1:
            raise ValueError(f"runs must be at least 1, got {runs}")
        self._judge = judge
        self._runs = runs
        self._skills = skills
        self._progress = progress

    def run(self, cases: Sequence[ReviewCase], split: str = "work") -> EvalReport:
        """``split`` is ``work`` (default: keep the holdout unseen), ``holdout`` or ``all``."""
        if split not in SPLITS:
            raise ValueError(f"unknown split {split!r} (have: {', '.join(SPLITS)})")
        chosen = [case for case in cases if split in {"all", case.split}]
        results = tuple(self._one(case) for case in chosen)
        return EvalReport(
            judge=None if self._judge is None else self._judge.name,
            model=None if self._judge is None else self._judge.model,
            split=split,
            runs_per_case=self._runs if self._judge is not None else 0,
            results=results,
            questions=QUESTIONS,
        )

    def _one(self, case: ReviewCase) -> CaseResult:
        if self._judge is None:
            return CaseResult(case)
        runs: list[JudgeVerdict] = []
        errors: list[str] = []
        skill = self._skills(case.skill)
        for attempt in range(1, self._runs + 1):
            try:
                verdict = self._judge.judge(case, skill, QUESTIONS)
            except JudgeError as exc:
                errors.append(str(exc)[:200])
                self._progress(f"{case.id} run {attempt}: error ({str(exc)[:80]})")
                continue
            runs.append(verdict)
            self._progress(
                f"{case.id} run {attempt}: {'pass' if verdict.passed else 'fail'} "
                f"in {verdict.duration_ms / 1000:.1f}s"
            )
        return CaseResult(case, tuple(runs), tuple(errors))

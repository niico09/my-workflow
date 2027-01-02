"""Run a live reviewer with a skill over review cases and score findings against root causes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.evals.application.ports import JudgeError, LiveReviewerError
from herdr_kit.evals.application.run_review_eval import SPLITS
from herdr_kit.evals.domain.judge import QUESTIONS, JudgeVerdict
from herdr_kit.evals.domain.review_case import RecordedReview
from herdr_kit.evals.domain.scoring import CaseResult, EvalReport

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from herdr_kit.evals.application.ports import Judge, LiveReviewer
    from herdr_kit.evals.domain.review_case import ReviewCase, Verdict


class RunLiveReviewEval:
    """Executes a live reviewer per case and scores findings at the root-cause level."""

    def __init__(
        self,
        reviewer: LiveReviewer,
        *,
        runs: int = 1,
        skills: Callable[[str], str | None] = lambda _skill: None,
        judge: Judge | None = None,
        progress: Callable[[str], None] = lambda _line: None,
    ) -> None:
        if runs < 1:
            raise ValueError(f"runs must be at least 1, got {runs}")
        self._reviewer = reviewer
        self._runs = runs
        self._skills = skills
        self._judge = judge
        self._progress = progress

    def run(self, cases: Sequence[ReviewCase], split: str = "work") -> EvalReport:
        if split not in SPLITS:
            raise ValueError(f"unknown split {split!r} (have: {', '.join(SPLITS)})")
        chosen = [case for case in cases if split in {"all", case.split}]
        results = tuple(self._one(case) for case in chosen)
        return EvalReport(
            judge=self._reviewer.name,
            model=self._reviewer.model,
            split=split,
            runs_per_case=self._runs,
            results=results,
            questions=QUESTIONS if self._judge is not None else (),
        )

    def _one(self, case: ReviewCase) -> CaseResult:
        runs: list[JudgeVerdict] = []
        errors: list[str] = []
        skill = self._skills(case.skill)
        for attempt in range(1, self._runs + 1):
            try:
                output = self._reviewer.review(case, skill)
            except LiveReviewerError as exc:
                prefix = "timeout: " if exc.timed_out else ""
                msg = f"{prefix}{str(exc)[:190]}"
                errors.append(msg)
                self._progress(f"{case.id} run {attempt}: error ({msg[:80]})")
                continue

            finding_lines = output.finding_lines
            diagnosis_correct: bool | None = None
            suggested_fix_valid: bool | None = None
            answers: dict[str, Verdict] = {
                "live-verdict-matches-label": (
                    "pass" if output.verdict == case.label.verdict else "fail"
                )
            }
            duration_ms = output.duration_ms
            in_tokens = output.input_tokens
            out_tokens = output.output_tokens
            cost_usd = output.cost_usd

            if self._judge is not None:
                reviewed_case = case.model_copy(
                    update={
                        "review": RecordedReview(verdict=output.verdict, findings=finding_lines)
                    }
                )
                try:
                    graded = self._judge.judge(reviewed_case, skill, QUESTIONS)
                except JudgeError as exc:
                    errors.append(f"judge: {str(exc)[:180]}")
                else:
                    answers = dict(graded.answers)
                    diagnosis_correct = graded.diagnosis_correct
                    suggested_fix_valid = graded.suggested_fix_valid
                    duration_ms += graded.duration_ms
                    if graded.input_tokens is not None:
                        in_tokens = (in_tokens or 0) + graded.input_tokens
                    if graded.output_tokens is not None:
                        out_tokens = (out_tokens or 0) + graded.output_tokens
                    if graded.cost_usd is not None:
                        cost_usd = (cost_usd or 0.0) + graded.cost_usd

            runs.append(
                JudgeVerdict(
                    answers=answers,
                    duration_ms=duration_ms,
                    input_tokens=in_tokens,
                    output_tokens=out_tokens,
                    cost_usd=cost_usd,
                    diagnosis_correct=diagnosis_correct,
                    suggested_fix_valid=suggested_fix_valid,
                    findings=finding_lines,
                    live_verdict=output.verdict,
                )
            )
            self._progress(
                f"{case.id} run {attempt}: verdict={output.verdict} "
                f"findings={len(finding_lines)} in {duration_ms / 1000:.1f}s"
            )
        return CaseResult(case, tuple(runs), tuple(errors))

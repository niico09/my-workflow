"""Scores of a review eval: deterministic label checks first, the judge's figures after.

Every figure is a count and its denominator. Agreement with the labels is reported apart
for confirmed labels, because provisional labels are drafts and not ground truth.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from herdr_kit.evals.domain.judge import JudgeQuestion, JudgeVerdict
    from herdr_kit.evals.domain.review_case import ReviewCase, Verdict
    from herdr_kit.evals.domain.root_cause_scoring import RootCauseMetrics


@dataclass(frozen=True, slots=True)
class Ratio:
    count: int
    of: int

    @property
    def rate(self) -> float | None:
        return self.count / self.of if self.of else None

    def to_document(self) -> dict[str, object]:
        rate = self.rate
        rounded = None if rate is None else round(rate, 4)
        return {"count": self.count, "of": self.of, "rate": rounded}

    def text(self) -> str:
        rate = self.rate
        return "n/d" if rate is None else f"{self.count}/{self.of} ({rate:.0%})"


@dataclass(frozen=True, slots=True)
class CaseResult:
    case: ReviewCase
    runs: tuple[JudgeVerdict, ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def majority_passed(self) -> bool | None:
        if not self.runs:
            return None
        return sum(run.passed for run in self.runs) * 2 > len(self.runs)

    @property
    def consistent(self) -> bool | None:
        if len(self.runs) < 2:  # noqa: PLR2004 (agreement needs two runs)
            return None
        return len({run.passed for run in self.runs}) == 1

    @property
    def majority_live_verdict(self) -> Verdict | None:
        verdicts = [run.live_verdict for run in self.runs if run.live_verdict is not None]
        if not verdicts:
            return None
        passes = verdicts.count("pass")
        fails = verdicts.count("fail")
        if passes == fails:
            return None
        return "pass" if passes > fails else "fail"

    def majority_answer(self, question_id: str) -> str | None:
        answers = [run.answers.get(question_id) for run in self.runs]
        passes = answers.count("pass")
        fails = answers.count("fail")
        if passes == fails:
            return None
        return "pass" if passes > fails else "fail"

    def to_document(self) -> dict[str, object]:
        return {
            "id": self.case.id,
            "label": self.case.label.verdict,
            "label_status": self.case.label.label_status,
            "gate": self.case.review.verdict,
            "judge_passed": [run.passed for run in self.runs],
            "answers": [dict(run.answers) for run in self.runs],
            "duration_ms": [run.duration_ms for run in self.runs],
            "live_verdict": self.majority_live_verdict,
            "errors": list(self.errors),
        }


def _sum(values: Sequence[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return sum(known) if known else None


@dataclass(frozen=True, slots=True)
class EvalReport:
    judge: str | None
    model: str | None
    split: str
    runs_per_case: int
    results: tuple[CaseResult, ...]
    questions: tuple[JudgeQuestion, ...]

    @property
    def cases(self) -> tuple[ReviewCase, ...]:
        return tuple(result.case for result in self.results)

    def gate_agreement(self, *, confirmed_only: bool = False) -> Ratio:
        """The gate's recorded verdict equals the label."""
        cases = [c for c in self.cases if not confirmed_only or c.label.label_status == "confirmed"]
        return Ratio(sum(c.recorded_matches_label for c in cases), len(cases))

    @property
    def missed_defects(self) -> Ratio:
        owed_fail = [c for c in self.cases if c.label.verdict == "fail"]
        return Ratio(sum(c.review.verdict == "pass" for c in owed_fail), len(owed_fail))

    @property
    def false_alarms(self) -> Ratio:
        owed_pass = [c for c in self.cases if c.label.verdict == "pass"]
        return Ratio(sum(c.review.verdict == "fail" for c in owed_pass), len(owed_pass))

    @property
    def reverted_after_pass(self) -> Ratio:
        """Of the cases whose revert status is known, those the gate passed and were reverted."""
        known = [c for c in self.cases if c.reverted is not None]
        hits = sum(bool(c.reverted) and c.review.verdict == "pass" for c in known)
        return Ratio(hits, len(known))

    @property
    def judged(self) -> tuple[CaseResult, ...]:
        return tuple(result for result in self.results if result.runs)

    @property
    def judge_runs(self) -> Ratio:
        """Runs that returned an answer, of the runs attempted."""
        done = sum(len(result.runs) for result in self.results)
        return Ratio(done, done + sum(len(result.errors) for result in self.results))

    def question_pass(self, question_id: str) -> Ratio:
        answers = [run.answers.get(question_id) for result in self.results for run in result.runs]
        return Ratio(answers.count("pass"), len(answers))

    @property
    def judge_vs_label(self) -> Ratio:
        """The judge's majority (review passes) equals the label (the gate's verdict was right)."""
        judged = self.judged
        return Ratio(
            sum(r.majority_passed == r.case.recorded_matches_label for r in judged), len(judged)
        )

    @property
    def consistency(self) -> Ratio:
        known = [r.consistent for r in self.results if r.consistent is not None]
        return Ratio(sum(known), len(known))

    @property
    def calibration(self) -> Ratio:
        """The judge's majority answer equals the owner's note, over every note given."""
        hits = total = 0
        for result in self.judged:
            for question_id, note in result.case.label.notes.items():
                total += 1
                hits += result.majority_answer(question_id) == note
        return Ratio(hits, total)

    def _runs(self) -> list[JudgeVerdict]:
        return [run for result in self.results for run in result.runs]

    @property
    def mean_duration_ms(self) -> float | None:
        runs = self._runs()
        return sum(run.duration_ms for run in runs) / len(runs) if runs else None

    @property
    def total_duration_ms(self) -> int:
        return sum(run.duration_ms for run in self._runs())

    def usage(self) -> dict[str, float | None]:
        runs = self._runs()
        return {
            "input_tokens": _sum([run.input_tokens for run in runs]),
            "output_tokens": _sum([run.output_tokens for run in runs]),
            "cost_usd": _sum([run.cost_usd for run in runs]),
        }

    @property
    def errored_cases(self) -> int:
        return sum(bool(r.errors) and not r.runs for r in self.results)

    @property
    def timed_out_cases(self) -> int:
        from herdr_kit.evals.domain.root_cause_scoring import is_timeout_error  # noqa: PLC0415

        return sum(
            bool(r.errors) and not r.runs and any(is_timeout_error(e) for e in r.errors)
            for r in self.results
        )

    @property
    def live_verdict_accuracy(self) -> Ratio:
        """Live reviewer verdict equals case label, over completed live-reviewed cases only."""
        scored = [r for r in self.results if r.majority_live_verdict is not None]
        hits = sum(r.majority_live_verdict == r.case.label.verdict for r in scored)
        return Ratio(hits, len(scored))

    @property
    def root_cause_metrics(self) -> RootCauseMetrics:
        from herdr_kit.evals.domain.root_cause_scoring import score_root_causes  # noqa: PLC0415

        return score_root_causes(self.results)

    def to_document(self) -> dict[str, object]:
        return {
            "judge": self.judge,
            "model": self.model,
            "split": self.split,
            "runs_per_case": self.runs_per_case,
            "cases": len(self.results),
            "labels": {
                "provisional": sum(c.label.label_status == "provisional" for c in self.cases),
                "confirmed": sum(c.label.label_status == "confirmed" for c in self.cases),
            },
            "gate_agreement": self.gate_agreement().to_document(),
            "gate_agreement_confirmed": self.gate_agreement(confirmed_only=True).to_document(),
            "missed_defects": self.missed_defects.to_document(),
            "false_alarms": self.false_alarms.to_document(),
            "reverted_after_pass": self.reverted_after_pass.to_document(),
            "judge_runs": self.judge_runs.to_document(),
            "questions": {q.id: self.question_pass(q.id).to_document() for q in self.questions},
            "judge_vs_label": self.judge_vs_label.to_document(),
            "consistency": self.consistency.to_document(),
            "calibration": self.calibration.to_document(),
            "mean_duration_ms": None
            if self.mean_duration_ms is None
            else round(self.mean_duration_ms),
            "total_duration_ms": self.total_duration_ms,
            **self.usage(),
            "errored_cases": self.errored_cases,
            "timed_out_cases": self.timed_out_cases,
            "live_verdict_accuracy": self.live_verdict_accuracy.to_document(),
            "root_cause": self.root_cause_metrics.to_document(),
            "results": [result.to_document() for result in self.results],
        }

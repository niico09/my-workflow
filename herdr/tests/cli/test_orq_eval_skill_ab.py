"""CLI test for ``herdr-orq eval-skill-ab`` with fake judge and mocked tracker."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from herdr_kit.adapters.review_case_file import JsonlCaseStore
from herdr_kit.cli.exit_codes import EXIT_OK
from herdr_kit.cli.orq import build_parser
from herdr_kit.cli.orq_evals import run_eval_ab
from herdr_kit.evals.application.ports import ExperimentRunSummary
from herdr_kit.evals.domain.judge import JudgeQuestion, JudgeVerdict
from herdr_kit.evals.domain.review_case import (
    Label,
    RecordedReview,
    ReviewCase,
    ReviewInput,
    Verdict,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from herdr_kit.evals.domain.scoring import EvalReport


class _SkillAwareFakeJudge:
    name = "fake"
    model = "fake-1"

    def judge(
        self, case: ReviewCase, skill: str | None, questions: Sequence[JudgeQuestion]
    ) -> JudgeVerdict:
        passed = bool(skill and "STRICT" in skill)
        ans: Verdict = "pass" if passed else "fail"
        return JudgeVerdict(
            answers={q.id: ans for q in questions},
            duration_ms=1,
        )


class _FakeTracker:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def record_experiment(
        self,
        *,
        dataset_name: str,
        experiment_prefix: str,
        variant: str,
        report: EvalReport,
        metadata: Mapping[str, object] | None = None,
    ) -> ExperimentRunSummary | None:
        self.calls.append((dataset_name, variant))
        return ExperimentRunSummary(
            dataset_name=dataset_name,
            experiment_name=f"{experiment_prefix}-1",
            variant=variant,
            examples=len(report.results),
        )


def test_eval_skill_ab_compares_skills_and_logs_to_tracker(tmp_path: Path) -> None:
    dataset = tmp_path / "cases.jsonl"
    case = ReviewCase(
        schema_version=1,
        source="synthetic",
        id="c1",
        role="review",
        skill="review-correctness",
        split="work",
        input=ReviewInput(diff_stat="1 file", diff_excerpt="+a = 1"),
        review=RecordedReview(verdict="pass", findings=()),
        label=Label(verdict="pass", why="ok", label_status="confirmed"),
    )
    JsonlCaseStore(dataset).save([case])

    base_dir = tmp_path / "base-skills"
    (base_dir / "review-correctness").mkdir(parents=True)
    (base_dir / "review-correctness" / "SKILL.md").write_text("basic skill", encoding="utf-8")

    cand_dir = tmp_path / "cand-skills"
    (cand_dir / "review-correctness").mkdir(parents=True)
    (cand_dir / "review-correctness" / "SKILL.md").write_text("STRICT skill", encoding="utf-8")

    args = build_parser().parse_args(
        [
            "eval-skill-ab",
            "--dataset",
            str(dataset),
            "--skills-dir",
            str(base_dir),
            "--candidate-skills-dir",
            str(cand_dir),
            "--runs",
            "1",
            "--langsmith-dataset",
            "herdr-ab-test",
            "--json",
        ]
    )
    tracker = _FakeTracker()
    lines: list[str] = []

    code = run_eval_ab(
        args,
        judge=_SkillAwareFakeJudge(),
        tracker=tracker,
        environ={},
        out=lines.append,
    )

    assert code == EXIT_OK
    payload = json.loads("\n".join(lines))
    assert payload["improved"] == 1
    assert payload["regressed"] == 0
    assert payload["judge_vs_label_delta"] == 1.0
    assert tracker.calls == [("herdr-ab-test", "baseline"), ("herdr-ab-test", "candidate")]

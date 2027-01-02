"""Offline unit & CLI tests for ``--live-review`` mode (parser, adapter, scoring, LangSmith)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.langsmith_evals import LangSmithExperimentTracker
from herdr_kit.adapters.opencode_judge import TimedOutError
from herdr_kit.adapters.opencode_reviewer import (
    REVIEW_SYSTEM_PROMPT,
    OpenCodeLiveReviewer,
    _build_repair_prompt,
)
from herdr_kit.adapters.review_case_file import JsonlCaseStore
from herdr_kit.cli.exit_codes import EXIT_OK
from herdr_kit.cli.orq import build_parser
from herdr_kit.cli.orq_evals import run_eval, run_eval_ab
from herdr_kit.evals.application.ports import ExperimentRunSummary, LiveReviewerError
from herdr_kit.evals.domain.live_review import (
    LiveReviewOutput,
    LiveReviewParseError,
    StructuredFinding,
    parse_live_review_json,
    truncate_diff_for_review,
)
from herdr_kit.evals.domain.review_case import (
    Label,
    LineSpan,
    RecordedReview,
    ReviewCase,
    ReviewInput,
    RootCause,
    Verdict,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from herdr_kit.evals.domain.scoring import EvalReport


def _make_case(
    case_id: str,
    *,
    label: Verdict = "fail",
    root_causes: tuple[RootCause, ...] = (),
    tags: tuple[str, ...] = (),
    diff_excerpt: str = "+return a / b",
) -> ReviewCase:
    return ReviewCase(
        schema_version=1,
        id=case_id,
        role="review",
        skill="review-correctness",
        source="synthetic",
        split="holdout",
        tags=tags,
        root_causes=root_causes,
        input=ReviewInput(diff_stat="src/calc.py | 2 +-", diff_excerpt=diff_excerpt),
        review=RecordedReview(verdict="pass", findings=()),
        label=Label(verdict=label, why="bug or clean", label_status="confirmed"),
    )


def _opencode_stdout(text: str) -> str:
    ev1 = json.dumps({"type": "text", "part": {"text": text}})
    ev2 = json.dumps(
        {"type": "step_finish", "part": {"tokens": {"input": 100, "output": 25}, "cost": 0.0}}
    )
    return f"{ev1}\n{ev2}\n"


def test_parse_live_review_json_extracts_from_prose_and_fences() -> None:
    raw = (
        "Here is my review:\n```json\n"
        '{"verdict": "fail", "summary": "div by zero", "findings": ['
        '{"severity": "blocker", "file": "src/calc.py", "line": 12, "title": "zero div", '
        '"diagnosis": "b can be 0", "suggested_fix": "guard b == 0"}]}\n```\nDone."'
    )
    verdict, findings, summary = parse_live_review_json(raw)
    assert verdict == "fail"
    assert summary == "div by zero"
    assert len(findings) == 1
    assert findings[0].file == "src/calc.py"
    assert findings[0].line == 12
    assert "src/calc.py:12" in findings[0].to_finding_line()


def test_parse_live_review_json_rejects_non_json() -> None:
    with pytest.raises(LiveReviewParseError):
        parse_live_review_json("no json here at all")


def test_truncate_diff_for_review_respects_budget() -> None:
    big = "\n".join(f"+line {i}" for i in range(500))
    out, truncated = truncate_diff_for_review(big, max_chars=400)
    assert truncated is True
    assert len(out) <= 450
    assert "diff truncated for review" in out


def test_opencode_live_reviewer_repairs_once_and_does_not_retry_timeout() -> None:
    case = _make_case("c1")
    calls: list[str] = []

    def repair_runner(
        argv: list[str], _env: dict[str, str], _cwd: Path, _timeout: float
    ) -> tuple[int, str, str]:
        calls.append(argv[-1])
        if len(calls) == 1:
            return 0, _opencode_stdout("sorry, plain text without json"), ""
        return 0, _opencode_stdout('{"verdict": "pass", "summary": "ok", "findings": []}'), ""

    reviewer = OpenCodeLiveReviewer("fake-m", runner=repair_runner, clock=lambda: 1.0)
    out = reviewer.review(case, "skill text")
    assert len(calls) == 2
    assert out.verdict == "pass"
    assert out.input_tokens == 200

    timeout_calls = 0

    def timeout_runner(
        _argv: list[str], _env: dict[str, str], _cwd: Path, _timeout: float
    ) -> tuple[int, str, str]:
        nonlocal timeout_calls
        timeout_calls += 1
        raise TimedOutError("opencode timed out after 300s")

    reviewer_t = OpenCodeLiveReviewer("fake-m", runner=timeout_runner, clock=lambda: 1.0)
    with pytest.raises(LiveReviewerError) as exc_info:
        reviewer_t.review(case, "skill text")
    assert exc_info.value.timed_out is True
    assert timeout_calls == 1


class _FakeLiveReviewer:
    name = "fake-live"
    model = "fake-1"

    def review(self, case: ReviewCase, skill: str | None) -> LiveReviewOutput:
        if case.id == "timeout-case":
            raise LiveReviewerError("opencode timed out after 300s", timed_out=True)
        is_b = bool(skill and "VARIANT_B" in skill)
        if case.id == "bug-case":
            if is_b:
                return LiveReviewOutput(
                    verdict="fail",
                    findings=(
                        StructuredFinding(
                            severity="blocker",
                            file="src/calc.py",
                            line=11,
                            title="div by zero",
                            diagnosis="b can be 0",
                            suggested_fix="check b != 0",
                        ),
                    ),
                    duration_ms=50,
                )
            return LiveReviewOutput(verdict="pass", findings=(), duration_ms=40)
        # clean-case: variant A produces 1 FP, variant B stays clean
        if not is_b:
            return LiveReviewOutput(
                verdict="fail",
                findings=(
                    StructuredFinding(
                        severity="major",
                        file="src/helper.py",
                        line=5,
                        title="style nit",
                        diagnosis="naming",
                        suggested_fix="rename",
                    ),
                ),
                duration_ms=30,
            )
        return LiveReviewOutput(verdict="pass", findings=(), duration_ms=30)


class _FakeTracker:
    def __init__(self) -> None:
        self.reports: dict[str, EvalReport] = {}

    def record_experiment(
        self,
        *,
        dataset_name: str,
        experiment_prefix: str,
        variant: str,
        report: EvalReport,
        metadata: Mapping[str, object] | None = None,
    ) -> ExperimentRunSummary | None:
        _ = metadata
        self.reports[variant] = report
        return ExperimentRunSummary(
            dataset_name=dataset_name,
            experiment_name=f"{experiment_prefix}-1",
            variant=variant,
            examples=len(report.results),
        )


def test_cli_eval_skill_ab_and_eval_reviews_live_review_mode(tmp_path: Path) -> None:
    rc = RootCause(
        id="fix-pr-12",
        summary="zero division",
        spans=(LineSpan(file="src/calc.py", start_line=10, end_line=12),),
    )
    cases = [
        _make_case("bug-case", label="fail", root_causes=(rc,)),
        _make_case("clean-case", label="pass", tags=("clean-pr",)),
        _make_case("timeout-case", label="fail", root_causes=(rc,)),
    ]
    dataset = tmp_path / "holdout.jsonl"
    JsonlCaseStore(dataset).save(cases)

    base_dir = tmp_path / "base"
    cand_dir = tmp_path / "cand"
    (base_dir / "review-correctness").mkdir(parents=True)
    (cand_dir / "review-correctness").mkdir(parents=True)
    (base_dir / "review-correctness" / "SKILL.md").write_text("BASELINE", encoding="utf-8")
    (cand_dir / "review-correctness" / "SKILL.md").write_text("VARIANT_B", encoding="utf-8")

    tracker = _FakeTracker()
    args = build_parser().parse_args(
        [
            "eval-skill-ab",
            "--dataset",
            str(dataset),
            "--skills-dir",
            str(base_dir),
            "--candidate-skills-dir",
            str(cand_dir),
            "--split",
            "holdout",
            "--runs",
            "1",
            "--live-review",
            "--langsmith-dataset",
            "demo-ds",
            "--json",
        ]
    )
    out_lines: list[str] = []
    code = run_eval_ab(args, reviewer=_FakeLiveReviewer(), tracker=tracker, out=out_lines.append)
    assert code == EXIT_OK
    doc = json.loads("\n".join(out_lines))
    # Timeout case excluded from denominators and counted apart
    assert doc["baseline"]["errored_cases"] == 1
    assert doc["baseline"]["timed_out_cases"] == 1
    assert doc["baseline"]["live_verdict_accuracy"]["count"] == 0
    assert doc["baseline"]["live_verdict_accuracy"]["of"] == 2
    assert doc["candidate"]["live_verdict_accuracy"]["count"] == 2
    assert doc["candidate"]["live_verdict_accuracy"]["of"] == 2
    assert doc["baseline"]["root_cause"]["recall"] == {"count": 0, "of": 1, "rate": 0.0}
    assert doc["candidate"]["root_cause"]["recall"] == {"count": 1, "of": 1, "rate": 1.0}
    assert doc["baseline"]["root_cause"]["clean_pr_fp_groups"] == 1
    assert doc["candidate"]["root_cause"]["clean_pr_fp_groups"] == 0
    # Without separate judge, diagnosis_correct / suggested_fix_valid stay n/d (of == 0)
    assert doc["candidate"]["root_cause"]["diagnosis_correct"]["of"] == 0
    assert doc["candidate"]["root_cause"]["suggested_fix_valid"]["of"] == 0
    assert set(tracker.reports.keys()) == {"baseline", "candidate"}

    # Also verify single-variant eval-reviews --live-review
    args_single = build_parser().parse_args(
        [
            "eval-reviews",
            "--dataset",
            str(dataset),
            "--skills-dir",
            str(cand_dir),
            "--split",
            "holdout",
            "--runs",
            "1",
            "--live-review",
        ]
    )
    single_lines: list[str] = []
    code_s = run_eval(args_single, out=single_lines.append, reviewer=_FakeLiveReviewer())
    assert code_s == EXIT_OK
    rendered = "\n".join(single_lines)
    assert "live verdict acc     2/2 (100%)" in rendered
    assert "root-cause recall    1/1 (100%)" in rendered
    assert "diagnosis correct    n/d" in rendered
    assert "timeouts=1" in rendered

    # Verify LangSmith adapter exports redacted live findings and live_verdict_accuracy evaluator
    class _LSClient:
        def __init__(self) -> None:
            self.evals: list[dict[str, object]] = []

        def has_dataset(self, *, dataset_name: str) -> bool:
            _ = dataset_name
            return False

        def create_dataset(self, dataset_name: str, *, description: str | None = None) -> object:
            _ = dataset_name, description
            return object()

        def read_dataset(self, *, dataset_name: str) -> object:
            _ = dataset_name
            return object()

        def list_examples(self, *, dataset_name: str) -> list[object]:
            _ = dataset_name
            return []

        def create_examples(
            self,
            *,
            inputs: list[dict[str, object]],
            outputs: list[dict[str, object]],
            dataset_name: str,
        ) -> object:
            _ = inputs, outputs, dataset_name
            return object()

        def evaluate(
            self,
            target: object,
            /,
            *,
            data: str,
            evaluators: list[object],
            experiment_prefix: str,
            metadata: dict[str, object] | None = None,
        ) -> object:
            self.evals.append(
                {
                    "data": data,
                    "evaluators": evaluators,
                    "prefix": experiment_prefix,
                    "metadata": metadata,
                    "target": target,
                }
            )
            return object()

    ls_client = _LSClient()
    ls_tracker = LangSmithExperimentTracker(
        {"LANGSMITH_API_KEY": "lsv2_" + "pt_dummy_key_123456"},
        client=ls_client,  # type: ignore[arg-type]
    )
    ls_tracker.record_experiment(
        dataset_name="demo-ds",
        experiment_prefix="demo-cand",
        variant="candidate",
        report=tracker.reports["candidate"],
    )
    assert len(ls_client.evals) == 1
    meta = ls_client.evals[0]["metadata"]
    assert isinstance(meta, dict)
    assert meta["live_verdict_accuracy"] == 1.0
    assert meta["timed_out_cases"] == 1


def test_cli_parses_judge_model_flag() -> None:
    args = build_parser().parse_args(
        [
            "eval-skill-ab",
            "--dataset",
            "cases.jsonl",
            "--candidate-skills-dir",
            "cand-skills",
            "--live-review",
            "--live-judge",
            "opencode",
            "--model",
            "opencode-go/deepseek-v4.1-flash",
            "--judge-model",
            "openai/gpt-6-luna",
        ]
    )
    assert args.model == "opencode-go/deepseek-v4.1-flash"
    assert args.judge_model == "openai/gpt-6-luna"


def test_reviewer_prompts_enforce_raw_json_without_fences() -> None:
    assert "starting with { and ending with }" in REVIEW_SYSTEM_PROMPT
    assert "no markdown fences" in REVIEW_SYSTEM_PROMPT
    repair = _build_repair_prompt("not json", "no valid JSON")
    assert "starting with { and ending with }" in repair
    assert "no markdown fences" in repair

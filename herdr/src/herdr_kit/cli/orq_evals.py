"""``herdr-orq label-reviews`` and ``eval-reviews``: label review cases, then score the gates.

The golden cases start with ``provisional`` labels drafted from the flows' records; only the
owner turns one into ``confirmed``::

    herdr-orq label-reviews --dataset evals/local/reviews.jsonl            # the table
    herdr-orq label-reviews --dataset ... --show CASE                       # one case in full
    herdr-orq label-reviews --dataset ... --case CASE --verdict fail --why "..."
    herdr-orq label-reviews --dataset ... --case CASE --verdict fail --note severity-calibrated=fail
    herdr-orq eval-reviews --dataset ... --runs 3 --judge opencode     # the work split
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.adapters.opencode_judge import DEFAULT_MODEL, OpenCodeJudge, skill_reader
from herdr_kit.adapters.opencode_reviewer import (
    DEFAULT_REVIEW_TIMEOUT_SECONDS,
    OpenCodeLiveReviewer,
)
from herdr_kit.adapters.review_case_file import JsonlCaseStore
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.evals.application.labels import LabelCases, UnknownCaseError
from herdr_kit.evals.application.run_live_review_eval import RunLiveReviewEval
from herdr_kit.evals.application.run_review_eval import SPLITS, RunReviewEval
from herdr_kit.evals.domain.ab_compare import compare_ab, format_ab_summary
from herdr_kit.evals.domain.judge import QUESTION_IDS
from herdr_kit.evals.domain.live_review import DEFAULT_MAX_DIFF_CHARS
from herdr_kit.evals.domain.review_case import CaseFormatError

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

    from herdr_kit.cli.orq_report import SubParsers
    from herdr_kit.evals.application.ports import ExperimentTracker, Judge, LiveReviewer
    from herdr_kit.evals.domain.review_case import ReviewCase, Verdict
    from herdr_kit.evals.domain.scoring import EvalReport


def add_label_parser(commands: SubParsers) -> None:
    label = commands.add_parser(
        "label-reviews", help="list, show, confirm or correct the labels of review cases"
    )
    label.add_argument("--dataset", required=True, help="a review cases JSONL file")
    label.add_argument("--show", metavar="CASE", help="print one case in full")
    label.add_argument("--case", metavar="CASE", help="the case to confirm or correct")
    label.add_argument("--verdict", choices=("pass", "fail"), help="the verdict the gate owed")
    label.add_argument("--why", help="your reason (default: keep the drafted one)")
    label.add_argument(
        "--note",
        action="append",
        default=[],
        metavar="QUESTION=pass|fail",
        help="your own answer to one judge question, for calibration (repeatable)",
    )
    label.set_defaults(parent=".")


def add_eval_parser(commands: SubParsers) -> None:
    evals = commands.add_parser("eval-reviews", help="score the review gates on labeled cases")
    evals.add_argument("--dataset", required=True, help="a review cases JSONL file")
    evals.add_argument("--split", choices=SPLITS, default="work", help="default: work")
    evals.add_argument("--runs", type=int, default=3, help="judge runs per case (default: 3)")
    evals.add_argument(
        "--judge", choices=("opencode", "none"), default="none", help="default: none (labels only)"
    )
    evals.add_argument("--model", help="reviewer/judge model (default: the adapter's)")
    evals.add_argument(
        "--judge-model",
        help="separate model for --live-judge (default: same as --model)",
    )
    evals.add_argument(
        "--live-review",
        action="store_true",
        help="run the live reviewer on each diff and score findings against root causes",
    )
    evals.add_argument(
        "--live-judge",
        choices=("none", "opencode"),
        default="none",
        help="optional separate judge over live-review findings (default: none)",
    )
    evals.add_argument(
        "--max-diff-chars",
        type=int,
        default=DEFAULT_MAX_DIFF_CHARS,
        help=f"cap diff chars in --live-review (default: {DEFAULT_MAX_DIFF_CHARS})",
    )
    evals.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="seconds per model call (default: 300 in --live-review, 180 otherwise)",
    )
    evals.add_argument(
        "--langsmith-dataset",
        default=None,
        help="optional LangSmith dataset name to log this evaluation experiment",
    )
    evals.add_argument("--limit", type=int, help="only the first N cases of the split")
    evals.add_argument(
        "--skills-dir", default=str(Path.home() / ".agents/skills"), help="where SKILL.md lives"
    )
    evals.add_argument("--out", help="write the full report JSON into this directory")
    evals.add_argument("--json", action="store_true", help="print the report as JSON")
    evals.set_defaults(parent=".")


def parse_notes(raw: list[str]) -> dict[str, Verdict]:
    notes: dict[str, Verdict] = {}
    for item in raw:
        question, _, answer = item.partition("=")
        if question not in QUESTION_IDS or answer not in {"pass", "fail"}:
            known = ", ".join(sorted(QUESTION_IDS))
            raise ValueError(f"bad --note {item!r}: want QUESTION=pass|fail, QUESTION in {known}")
        notes[question] = "pass" if answer == "pass" else "fail"
    return notes


def render_table(cases: list[ReviewCase]) -> str:
    lines = [f"{'case':<40} {'role':<7} {'split':<8} {'gate':<5} {'label':<5} status"]
    lines += [
        f"{c.id:<40} {c.role:<7} {c.split:<8} {c.review.verdict:<5} {c.label.verdict:<5} "
        f"{c.label.label_status}"
        for c in cases
    ]
    pending = sum(c.label.label_status == "provisional" for c in cases)
    lines.append(f"{len(cases)} case(s), {pending} provisional label(s) to confirm")
    return "\n".join(lines)


def render_case(case: ReviewCase) -> str:
    lines = [
        f"case {case.id}  role={case.role}  skill={case.skill}  source={case.source}  "
        f"split={case.split}  tags={','.join(case.tags) or '-'}",
        f"gate said: {case.review.verdict}   label: {case.label.verdict} "
        f"({case.label.label_status})   reverted: {case.reverted}",
        f"why: {case.label.why}",
        *[f"evidence: {item}" for item in case.label.evidence],
        "findings:",
        *[f"  - {finding}" for finding in case.review.findings],
        "diff stat:",
        case.input.diff_stat,
    ]
    return "\n".join(lines)


def run_label(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    labels = LabelCases(JsonlCaseStore(Path(args.dataset)))
    try:
        if args.case:
            if args.verdict is None:
                print("herdr-orq: --case needs --verdict pass|fail", file=sys.stderr)
                return EXIT_USAGE
            case = labels.confirm(args.case, args.verdict, args.why, parse_notes(args.note))
            out(f"{case.id}: label {case.label.verdict} (confirmed)")
        elif args.show:
            out(render_case(labels.case(args.show)))
        else:
            out(render_table(labels.cases()))
    except (CaseFormatError, UnknownCaseError, OSError, ValueError) as exc:
        print(f"herdr-orq: {exc}", file=sys.stderr)
        return EXIT_USAGE
    return EXIT_OK


def render_report(report: EvalReport) -> str:
    usage = report.usage()
    labels = report.to_document()["labels"]
    lines = [
        f"review eval: split={report.split} cases={len(report.results)} labels={labels}",
        "gate vs labels (deterministic; provisional labels are drafts):",
        f"  agreement            {report.gate_agreement().text()}",
        f"  agreement, confirmed {report.gate_agreement(confirmed_only=True).text()}",
        f"  missed defects       {report.missed_defects.text()}  (owed fail, gate passed)",
        f"  false alarms         {report.false_alarms.text()}  (owed pass, gate failed)",
        f"  reverted after pass  {report.reverted_after_pass.text()}  (revert status known)",
    ]
    if report.judge is None:
        lines.append("judge: none (pass --judge opencode to grade the reviews)")
        return "\n".join(lines)
    mean = report.mean_duration_ms
    rc = report.root_cause_metrics
    lines += [
        f"judge {report.judge} ({report.model}), {report.runs_per_case} run(s) per case:",
        f"  runs answered        {report.judge_runs.text()} "
        f"(errors={report.errored_cases}, timeouts={report.timed_out_cases})",
    ]
    if report.live_verdict_accuracy.of:
        fp_txt = "n/d" if rc.fp_per_clean_pr is None else f"{rc.fp_per_clean_pr:.2f}"
        lines += [
            f"  live verdict acc     {report.live_verdict_accuracy.text()}",
            f"  root-cause recall    {rc.recall.text()}",
            f"  root-cause precision {rc.precision.text()}",
            f"  FP / clean PR        {fp_txt} (clean PRs: {rc.clean_cases}, "
            f"clean FP groups: {rc.clean_pr_fp_groups})",
            f"  diagnosis correct    {rc.diagnosis_correct.text()}",
            f"  suggested fix valid  {rc.suggested_fix_valid.text()}",
        ]
    lines += [
        *[f"  {q.id:<22} {report.question_pass(q.id).text()} pass" for q in report.questions],
        f"  judge vs label       {report.judge_vs_label.text()}  (judge passes the review iff "
        "the gate matched the label)",
        f"  consistency          {report.consistency.text()}  (all runs agree)",
        f"  calibration          {report.calibration.text()}  (vs your --note answers)",
        f"  time                 mean {'n/d' if mean is None else f'{mean / 1000:.1f}s'} per "
        f"run, total {report.total_duration_ms / 1000:.1f}s",
        f"  tokens               in {_fmt(usage['input_tokens'])} out "
        f"{_fmt(usage['output_tokens'])}; cost {_fmt(usage['cost_usd'], money=True)}",
    ]
    return "\n".join(lines)


def _fmt(value: float | None, *, money: bool = False) -> str:
    if value is None:
        return "n/d (not reported)"
    return f"USD {value:.4f}" if money else f"{int(value)}"


def _stderr_progress(line: str) -> None:
    print(line, file=sys.stderr)


def _effective_timeout(args: argparse.Namespace, *, live_review: bool) -> float:
    raw = getattr(args, "timeout", None)
    if isinstance(raw, int | float):
        return float(raw)
    return DEFAULT_REVIEW_TIMEOUT_SECONDS if live_review else 180.0


def _reviewer(args: argparse.Namespace) -> LiveReviewer:
    return OpenCodeLiveReviewer(
        args.model or DEFAULT_MODEL,
        timeout_seconds=_effective_timeout(args, live_review=True),
        max_diff_chars=getattr(args, "max_diff_chars", DEFAULT_MAX_DIFF_CHARS),
    )


def run_eval(  # noqa: PLR0913
    args: argparse.Namespace,
    out: Callable[[str], None] = print,
    judge_factory: Callable[[argparse.Namespace], Judge | None] | None = None,
    *,
    reviewer: LiveReviewer | None = None,
    tracker: ExperimentTracker | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    try:
        cases = JsonlCaseStore(Path(args.dataset)).load()
    except (CaseFormatError, OSError) as exc:
        print(f"herdr-orq: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.runs < 1:
        print("herdr-orq: --runs must be at least 1", file=sys.stderr)
        return EXIT_USAGE
    chosen = [c for c in cases if args.split in {"all", c.split}][: args.limit]
    skills = skill_reader(Path(args.skills_dir).expanduser())
    if getattr(args, "live_review", False):
        active_reviewer = reviewer if reviewer is not None else _reviewer(args)
        opt_judge: Judge | None = None
        if getattr(args, "live_judge", "none") == "opencode":
            opt_judge = OpenCodeJudge(
                getattr(args, "judge_model", None) or args.model or DEFAULT_MODEL,
                timeout_seconds=_effective_timeout(args, live_review=False),
            )
        report = RunLiveReviewEval(
            active_reviewer,
            runs=args.runs,
            skills=skills,
            judge=opt_judge,
            progress=_stderr_progress,
        ).run(chosen, split=args.split)
    else:
        judge = (judge_factory or _judge)(args)
        report = RunReviewEval(
            judge,
            runs=args.runs,
            skills=skills,
            progress=_stderr_progress,
        ).run(chosen, split=args.split)
    document = report.to_document()
    ls_dataset = getattr(args, "langsmith_dataset", None)
    if ls_dataset:
        active_tracker = tracker
        if active_tracker is None:
            from herdr_kit.adapters.langsmith_evals import (  # noqa: PLC0415
                LangSmithExperimentTracker,
            )

            active_tracker = LangSmithExperimentTracker(os.environ if environ is None else environ)
        summary = active_tracker.record_experiment(
            dataset_name=ls_dataset,
            experiment_prefix=f"{ls_dataset}-eval",
            variant=str(Path(args.skills_dir).name or "baseline"),
            report=report,
            metadata={"live_review": bool(getattr(args, "live_review", False))},
        )
        if summary is not None:
            document["langsmith_experiment"] = summary.to_document()
    if args.out:
        directory = Path(args.out)
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        path = directory / f"review-eval-{args.split}-{stamp}.json"
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        print(f"report: {path}", file=sys.stderr)
    out(json.dumps(document, indent=2) if args.json else render_report(report))
    return EXIT_OK


def _judge(args: argparse.Namespace) -> Judge | None:
    if args.judge == "none":
        return None
    return OpenCodeJudge(
        args.model or DEFAULT_MODEL,
        timeout_seconds=_effective_timeout(args, live_review=False),
    )


def add_eval_ab_parser(commands: SubParsers) -> None:
    ab = commands.add_parser(
        "eval-skill-ab",
        help="run an A/B evaluation comparing a baseline vs edited review SKILL.md",
    )
    ab.add_argument("--dataset", required=True, help="a review cases JSONL file")
    ab.add_argument(
        "--skills-dir",
        default=str(Path.home() / ".agents/skills"),
        help="baseline skills directory (default ~/.agents/skills)",
    )
    ab.add_argument(
        "--candidate-skills-dir",
        required=True,
        help="directory containing the edited SKILL.md variant to compare",
    )
    ab.add_argument("--skill", help="filter cases to one skill name (e.g. review-correctness)")
    ab.add_argument("--split", choices=SPLITS, default="work", help="default: work")
    ab.add_argument("--runs", type=int, default=3, help="judge runs per case (default: 3)")
    ab.add_argument(
        "--judge",
        choices=("opencode", "none"),
        default="opencode",
        help="default: opencode",
    )
    ab.add_argument("--model", help="reviewer/judge model (default: the adapter's)")
    ab.add_argument(
        "--judge-model",
        help="separate model for --live-judge (default: same as --model)",
    )
    ab.add_argument(
        "--live-review",
        action="store_true",
        help="run a live reviewer with each skill variant on each diff and score findings",
    )
    ab.add_argument(
        "--live-judge",
        choices=("none", "opencode"),
        default="none",
        help="optional separate judge over live-review findings (default: none)",
    )
    ab.add_argument(
        "--max-diff-chars",
        type=int,
        default=DEFAULT_MAX_DIFF_CHARS,
        help=f"cap diff chars in --live-review (default: {DEFAULT_MAX_DIFF_CHARS})",
    )
    ab.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="seconds per model call (default: 300 in --live-review, 180 otherwise)",
    )
    ab.add_argument("--limit", type=int, help="only the first N cases of the split")
    ab.add_argument(
        "--langsmith-dataset",
        default=None,
        help="optional LangSmith dataset name to upload cases & log baseline/candidate experiments",
    )
    ab.add_argument("--out", help="write the full A/B comparison JSON into this directory")
    ab.add_argument("--json", action="store_true", help="print the A/B comparison as JSON")
    ab.set_defaults(parent=".")


def _record_ab_experiments(  # noqa: PLR0913 (CLI wiring)
    dataset_name: str,
    baseline_report: EvalReport,
    candidate_report: EvalReport,
    *,
    skill_filter: str | None,
    tracker: ExperimentTracker | None,
    environ: Mapping[str, str] | None,
) -> list[dict[str, object]]:
    active_tracker = tracker
    if active_tracker is None:
        from herdr_kit.adapters.langsmith_evals import (  # noqa: PLC0415 (optional dependency)
            LangSmithExperimentTracker,
        )

        active_tracker = LangSmithExperimentTracker(os.environ if environ is None else environ)
    experiments: list[dict[str, object]] = []
    for variant_name, rep in (("baseline", baseline_report), ("candidate", candidate_report)):
        summary = active_tracker.record_experiment(
            dataset_name=dataset_name,
            experiment_prefix=f"{dataset_name}-{variant_name}",
            variant=variant_name,
            report=rep,
            metadata={"skill_filter": skill_filter},
        )
        if summary is not None:
            experiments.append(summary.to_document())
    return experiments


def _run_ab_pair(
    args: argparse.Namespace,
    chosen_cases: list[ReviewCase],
    *,
    judge: Judge | None,
    reviewer: LiveReviewer | None,
) -> tuple[EvalReport, EvalReport]:
    base_skills = skill_reader(Path(args.skills_dir).expanduser())
    cand_skills = skill_reader(Path(args.candidate_skills_dir).expanduser())
    if getattr(args, "live_review", False):
        active_reviewer = reviewer if reviewer is not None else _reviewer(args)
        opt_judge: Judge | None = judge
        if opt_judge is None and getattr(args, "live_judge", "none") == "opencode":
            opt_judge = OpenCodeJudge(
                getattr(args, "judge_model", None) or args.model or DEFAULT_MODEL,
                timeout_seconds=_effective_timeout(args, live_review=False),
            )
        base = RunLiveReviewEval(
            active_reviewer,
            runs=args.runs,
            skills=base_skills,
            judge=opt_judge,
            progress=_stderr_progress,
        ).run(chosen_cases, split=args.split)
        cand = RunLiveReviewEval(
            active_reviewer,
            runs=args.runs,
            skills=cand_skills,
            judge=opt_judge,
            progress=_stderr_progress,
        ).run(chosen_cases, split=args.split)
        return base, cand
    chosen_judge = judge if judge is not None else _judge(args)
    base = RunReviewEval(chosen_judge, runs=args.runs, skills=base_skills).run(
        chosen_cases, split=args.split
    )
    cand = RunReviewEval(chosen_judge, runs=args.runs, skills=cand_skills).run(
        chosen_cases, split=args.split
    )
    return base, cand


def run_eval_ab(  # noqa: PLR0913
    args: argparse.Namespace,
    *,
    judge: Judge | None = None,
    reviewer: LiveReviewer | None = None,
    tracker: ExperimentTracker | None = None,
    environ: Mapping[str, str] | None = None,
    out: Callable[[str], None] = print,
) -> int:
    if args.runs < 1:
        print("herdr-orq: --runs must be at least 1", file=sys.stderr)
        return EXIT_USAGE
    if args.limit is not None and args.limit < 1:
        print("herdr-orq: --limit must be at least 1", file=sys.stderr)
        return EXIT_USAGE
    try:
        cases = JsonlCaseStore(Path(args.dataset)).load()
    except (OSError, CaseFormatError) as exc:
        print(f"herdr-orq: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.skill:
        cases = [c for c in cases if c.skill == args.skill]
    if not cases:
        print("herdr-orq: no matching review cases in dataset", file=sys.stderr)
        return EXIT_USAGE

    chosen_cases = [c for c in cases if args.split in {"all", c.split}][: args.limit]
    baseline_report, candidate_report = _run_ab_pair(
        args, chosen_cases, judge=judge, reviewer=reviewer
    )

    comparison = compare_ab(
        baseline_report,
        candidate_report,
        baseline_label=str(Path(args.skills_dir).name or "baseline"),
        candidate_label=str(Path(args.candidate_skills_dir).name or "candidate"),
    )

    experiments: list[dict[str, object]] = []
    if args.langsmith_dataset:
        try:
            experiments = _record_ab_experiments(
                args.langsmith_dataset,
                baseline_report,
                candidate_report,
                skill_filter=args.skill,
                tracker=tracker,
                environ=environ,
            )
        except RuntimeError as exc:
            print(f"herdr-orq: {exc}", file=sys.stderr)
            return EXIT_USAGE

    doc = comparison.to_document()
    if experiments:
        doc["langsmith_experiments"] = experiments

    if args.out:
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        (out_dir / f"review-ab-{stamp}.json").write_text(
            json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    if args.json:
        out(json.dumps(doc, indent=2, ensure_ascii=False))
    else:
        out(format_ab_summary(comparison))
        for exp in experiments:
            out(
                f"  langsmith      : {exp['variant']} -> {exp['experiment_name']} "
                f"(dataset {exp['dataset_name']}, {exp['examples']} examples)"
            )
    return EXIT_OK

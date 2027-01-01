"""``herdr-orq eval-dataset build``: mine real bug-fix PRs and clean PRs into a JSONL dataset."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

from herdr_kit.adapters.gh_dataset_source import GhGitDatasetSource, default_redactor
from herdr_kit.adapters.review_case_file import JsonlCaseStore
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.evals.application.build_dataset import BuildReviewDataset
from herdr_kit.evals.domain.dataset_builder import DatasetBuildConfig, DatasetBuildStats

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

    from herdr_kit.cli.orq_report import SubParsers
    from herdr_kit.evals.application.ports import Redactor, ReviewDatasetSource
    from herdr_kit.evals.domain.review_case import Source


def add_eval_dataset_parser(commands: SubParsers) -> None:
    ds = commands.add_parser(
        "eval-dataset",
        help="build review-eval datasets from real merged bug-fix and clean PRs",
    )
    sub = ds.add_subparsers(dest="dataset_action", required=True)
    build = sub.add_parser(
        "build",
        help="mine merged fix/revert PRs + clean PRs into a local redacted JSONL file",
    )
    build.add_argument("--repo", required=True, help="GitHub repository OWNER/REPO")
    build.add_argument(
        "--repo-path",
        help="local git checkout path for read-only git blame (strongly recommended)",
    )
    build.add_argument("--since", help="only PRs merged on or after YYYY-MM-DD")
    build.add_argument("--limit", type=int, default=60, help="max merged PRs to scan (default: 60)")
    build.add_argument(
        "--clean-ratio",
        type=float,
        default=1.0,
        help="target clean PRs per bug case (default: 1.0)",
    )
    build.add_argument(
        "--holdout",
        type=float,
        default=0.2,
        help="deterministic holdout split fraction in [0, 1] (default: 0.2)",
    )
    build.add_argument(
        "--max-diff-bytes",
        type=int,
        default=65_536,
        help="discard PRs whose diff exceeds this byte size (default: 65536)",
    )
    build.add_argument(
        "--clean-window-days",
        type=int,
        default=30,
        help="days after merge during which a fix touching the same file disqualifies a clean PR",
    )
    build.add_argument("--role", default="review", help="gate role label (default: review)")
    build.add_argument(
        "--skill", default="review-correctness", help="skill name (default: review-correctness)"
    )
    build.add_argument(
        "--source",
        choices=("other-org", "personal", "synthetic"),
        default="other-org",
        help="case source tag (default: other-org, stays in gitignored evals/local/)",
    )
    build.add_argument(
        "--out", required=True, help="output JSONL path (e.g. evals/local/repo.jsonl)"
    )
    build.add_argument("--json", action="store_true", help="print build stats as JSON")
    build.set_defaults(parent=".")


def format_build_stats(stats: DatasetBuildStats, out_path: Path) -> str:
    total = stats.bug_cases + stats.clean_cases
    lines = [
        f"eval-dataset build: {stats.repo} -> {out_path}",
        f"  scanned PRs   : {stats.scanned_prs} ({stats.fix_prs_found} fix/revert candidates)",
        f"  cases written : {total} ({stats.bug_cases} bug, {stats.clean_cases} clean)",
        f"  splits        : work={stats.work_split}, holdout={stats.holdout_split}",
    ]
    if stats.discarded:
        lines.append("  discarded:")
        for reason, count in sorted(stats.discarded.items()):
            lines.append(f"    {reason}: {count}")
    return "\n".join(lines)


def run_eval_dataset(
    args: argparse.Namespace,
    *,
    source: ReviewDatasetSource | None = None,
    redactor: Redactor | None = None,
    environ: Mapping[str, str] | None = None,
    out: Callable[[str], None] = print,
) -> int:
    err = _validate_args(args)
    if err is not None:
        print(f"herdr-orq: {err}", file=sys.stderr)
        return EXIT_USAGE
    repo_path = Path(args.repo_path).expanduser() if args.repo_path else None

    active_source = source if source is not None else GhGitDatasetSource(repo_path=repo_path)
    active_redactor = (
        redactor
        if redactor is not None
        else default_redactor(os.environ if environ is None else environ)
    )
    config = DatasetBuildConfig(
        repo=args.repo,
        since=args.since,
        limit=args.limit,
        clean_ratio=args.clean_ratio,
        holdout=args.holdout,
        max_diff_bytes=args.max_diff_bytes,
        clean_window_days=args.clean_window_days,
        role=args.role,
        skill=args.skill,
        source=cast("Source", args.source),
    )
    try:
        result = BuildReviewDataset(active_source, redactor=active_redactor).build(config)
    except RuntimeError as exc:
        print(f"herdr-orq: {exc}", file=sys.stderr)
        return EXIT_USAGE

    out_path = Path(args.out).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    JsonlCaseStore(out_path).save(list(result.cases))

    doc = result.stats.to_document()
    doc["out"] = str(out_path)
    if args.json:
        out(json.dumps(doc, indent=2, ensure_ascii=False))
    else:
        out(format_build_stats(result.stats, out_path))
    return EXIT_OK


def _validate_args(args: argparse.Namespace) -> str | None:
    if args.limit < 1:
        return "--limit must be at least 1"
    if not (0.0 <= args.holdout <= 1.0):
        return "--holdout must be between 0.0 and 1.0"
    if args.clean_ratio < 0.0:
        return "--clean-ratio must be >= 0"
    if args.max_diff_bytes < 1:
        return "--max-diff-bytes must be at least 1"
    if args.repo_path and not Path(args.repo_path).expanduser().is_dir():
        return f"--repo-path not found: {args.repo_path}"
    return None

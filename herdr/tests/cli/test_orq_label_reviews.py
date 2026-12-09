"""``herdr-orq label-reviews`` lists, shows and confirms labels in a cases file."""

from __future__ import annotations

import shutil
from pathlib import Path

from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.cli.orq import build_parser
from herdr_kit.cli.orq_evals import run_label
from herdr_kit.evals.domain.review_case import parse_cases

FIXTURES = Path(__file__).parents[2] / "evals" / "fixtures" / "reviews.jsonl"


def run(dataset: Path, *argv: str) -> tuple[int, list[str]]:
    lines: list[str] = []
    args = build_parser().parse_args(["label-reviews", "--dataset", str(dataset), *argv])
    return run_label(args, lines.append), lines


def test_the_table_counts_the_labels_still_to_confirm(tmp_path: Path) -> None:
    dataset = tmp_path / "reviews.jsonl"
    shutil.copy(FIXTURES, dataset)

    code, lines = run(dataset)

    assert code == EXIT_OK
    assert lines[0].endswith("5 provisional label(s) to confirm")


def test_confirming_writes_the_label_back(tmp_path: Path) -> None:
    dataset = tmp_path / "reviews.jsonl"
    shutil.copy(FIXTURES, dataset)

    code, _ = run(dataset, "--case", "syn-qa-deleted-tests", "--verdict", "fail", "--why", "ok")

    assert code == EXIT_OK
    case = next(c for c in parse_cases(dataset.read_text()) if c.id == "syn-qa-deleted-tests")
    assert (case.label.label_status, case.label.why) == ("confirmed", "ok")


def test_show_prints_the_evidence_and_a_missing_verdict_is_a_usage_error(tmp_path: Path) -> None:
    code, lines = run(FIXTURES, "--show", "syn-qa-missed-suffix-regex")
    assert code == EXIT_OK
    assert "evidence:" in lines[0]

    assert run(FIXTURES, "--case", "syn-qa-deleted-tests")[0] == EXIT_USAGE
    assert run(tmp_path / "missing.jsonl")[0] == EXIT_USAGE

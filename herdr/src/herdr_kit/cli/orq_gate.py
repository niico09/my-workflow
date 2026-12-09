"""``herdr-orq gate --baseline ID --candidate ID [--min-runs N] [--parent DIR] [--json]``.

Decides from past runs whether a candidate harness may replace the baseline: it mines
the failures of every run journal (see :mod:`herdr_kit.cli.orq_failures`) and compares
the two harness ids' failure rates (see :mod:`herdr_kit.orchestration.domain.harness_gate`).
Exits 0 to promote, :data:`EXIT_NOT_PROMOTED` on a regression or no improvement, and
:data:`EXIT_INSUFFICIENT` when a harness has fewer runs than ``--min-runs``. Read-only: it
never switches harness, writes, or runs an agent; a human still merges the candidate.
"""

from __future__ import annotations

import argparse
import json
from typing import TYPE_CHECKING

from herdr_kit.cli.exit_codes import EXIT_INSUFFICIENT, EXIT_NOT_PROMOTED, EXIT_OK
from herdr_kit.cli.orq_failures import load_journals, out_skipped
from herdr_kit.cli.orq_report import ND, fmt_rate
from herdr_kit.orchestration.domain.failure_mining import mine_failures
from herdr_kit.orchestration.domain.harness_gate import (
    GateDecision,
    GateVerdict,
    MetricComparison,
    MetricOutcome,
    evaluate_gate,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from herdr_kit.adapters.fs_run_store import FilesystemRunStore
    from herdr_kit.cli.orq_report import SubParsers

DEFAULT_MIN_RUNS = 3
_EXIT = {
    GateVerdict.PROMOTE: EXIT_OK,
    GateVerdict.REJECT: EXIT_NOT_PROMOTED,
    GateVerdict.NO_IMPROVEMENT: EXIT_NOT_PROMOTED,
    GateVerdict.INSUFFICIENT: EXIT_INSUFFICIENT,
}


def add_gate_parser(commands: SubParsers) -> None:
    """Register the ``gate`` subcommand on herdr-orq's subparsers."""
    gate = commands.add_parser(
        "gate",
        help="compare a candidate harness with the baseline on past runs' failure rates; "
        "exit 0 only if it improves one and regresses none",
    )
    gate.add_argument("--baseline", metavar="ID", required=True, help="the current harness id")
    gate.add_argument("--candidate", metavar="ID", required=True, help="the harness id to judge")
    gate.add_argument(
        "--min-runs",
        metavar="N",
        type=_positive,
        default=DEFAULT_MIN_RUNS,
        help=f"runs each harness needs before anything is decided (default: {DEFAULT_MIN_RUNS})",
    )
    gate.add_argument("--parent", default=".", help="parent directory (default: .)")
    gate.add_argument("--json", action="store_true", help="print one JSON object")


def run_gate(
    store: FilesystemRunStore, args: argparse.Namespace, out: Callable[[str], None] = print
) -> int:
    """Raises ``ValueError`` (a usage error) when both ids are the same."""
    journals = load_journals(store)
    decision = evaluate_gate(
        mine_failures(journals.readable),
        baseline=args.baseline,
        candidate=args.candidate,
        min_runs=args.min_runs,
    )
    if args.json:
        document = {**decision.to_document(), "skipped": list(journals.skipped)}
        out(json.dumps(document, indent=1, ensure_ascii=False))
    else:
        out(render_gate(decision))
        out_skipped(journals, out)
    return _EXIT[decision.verdict]


def render_gate(decision: GateDecision) -> str:
    lines = [
        f"herdr-orq gate: baseline {decision.baseline}: {decision.baseline_runs} run(s)",
        f"                candidate {decision.candidate}: {decision.candidate_runs} run(s)",
        *(_metric_line(metric) for metric in decision.metrics),
    ]
    if decision.verdict is GateVerdict.INSUFFICIENT:
        verdict = f"insufficient (needs {decision.min_runs} run(s) per harness)"
    else:
        improved = decision.count(MetricOutcome.IMPROVED)
        regressed = decision.count(MetricOutcome.REGRESSED)
        verdict = f"{decision.verdict.value} ({improved} improved, {regressed} regressed)"
    return "\n".join([*lines, f"verdict: {verdict}"])


def _metric_line(metric: MetricComparison) -> str:
    label = metric.name.replace("_", " ")
    before = ND if metric.baseline is None else fmt_rate(metric.baseline)
    after = ND if metric.candidate is None else fmt_rate(metric.candidate)
    return f"  {label}: {before} -> {after}  {metric.outcome.value}"


def _positive(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        msg = f"must be a whole number, got {raw!r}"
        raise argparse.ArgumentTypeError(msg) from None
    if value < 1:
        msg = f"must be 1 or more, got {value}"
        raise argparse.ArgumentTypeError(msg)
    return value

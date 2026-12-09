"""``herdr-orq failures [--parent DIR] [--harness ID] [--json]``: failures per harness.

Reads every run's ``events.jsonl`` under ``<parent>/.herdr/runs/`` and groups planning
failures, tasks whose first review failed, capped tasks and failed verification attempts
by the harness id their ``agent_call`` entries name (``unknown`` for journals written
before that field). Read-only: nothing is written and no agent, flow or herdr is touched.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from herdr_kit.cli.exit_codes import EXIT_OK
from herdr_kit.cli.orq_report import UNREADABLE, fmt_rate
from herdr_kit.orchestration.domain.failure_mining import (
    FailureReport,
    HarnessFailures,
    RunJournal,
    mine_failures,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from herdr_kit.adapters.fs_run_store import FilesystemRunStore
    from herdr_kit.cli.orq_report import SubParsers


def add_failures_parser(commands: SubParsers) -> None:
    """Register the ``failures`` subcommand on herdr-orq's subparsers."""
    failures = commands.add_parser(
        "failures",
        help="planning failures, failed first reviews, caps and failed verifications "
        "of every run, grouped by harness id",
    )
    failures.add_argument("--parent", default=".", help="parent directory (default: .)")
    failures.add_argument(
        "--harness",
        metavar="ID",
        default=None,
        help="only this harness id (<name>@<version>+<digest>, or 'unknown')",
    )
    failures.add_argument("--json", action="store_true", help="print one JSON object")


def run_failures(
    store: FilesystemRunStore, args: argparse.Namespace, out: Callable[[str], None] = print
) -> int:
    """A run whose journal cannot be read is skipped and listed by id (never its content)."""
    journals = load_journals(store)
    report = mine_failures(journals.readable, harness=args.harness)
    if args.json:
        document = {
            **report.to_document(),
            "harness_filter": args.harness,
            "skipped": list(journals.skipped),
        }
        out(json.dumps(document, indent=1, ensure_ascii=False))
        return EXIT_OK
    out(render_failures(report, runs=journals.total, harness=args.harness))
    out_skipped(journals, out)
    return EXIT_OK


@dataclass(frozen=True, slots=True)
class LoadedJournals:
    """Every run's journal under a parent: the readable ones and the ids of the others."""

    readable: tuple[RunJournal, ...]
    skipped: tuple[str, ...]

    @property
    def total(self) -> int:
        return len(self.readable) + len(self.skipped)


def load_journals(store: FilesystemRunStore) -> LoadedJournals:
    readable: list[RunJournal] = []
    skipped: list[str] = []
    for run_id in store.list_ids():
        try:
            readable.append(RunJournal(str(run_id), store.events(run_id)))
        except UNREADABLE:
            skipped.append(str(run_id))
    return LoadedJournals(tuple(readable), tuple(skipped))


def out_skipped(journals: LoadedJournals, out: Callable[[str], None]) -> None:
    for run_id in journals.skipped:
        out(f"{run_id}  unreadable journal (skipped)")


def render_failures(report: FailureReport, *, runs: int, harness: str | None) -> str:
    if not runs:
        return "herdr-orq failures: no runs"
    if not report.groups:
        return f"herdr-orq failures: no run used harness {harness}"
    lines = [f"herdr-orq failures: {runs} run(s), {len(report.groups)} harness id(s)"]
    for group in report.groups:
        lines += ["", *_group_lines(group)]
    return "\n".join(lines)


def _group_lines(group: HarnessFailures) -> list[str]:
    lines = [
        f"harness {group.harness}: {group.runs} run(s), {group.tasks} task(s)",
        f"  planning failed: {fmt_rate(group.planning_failed)}"
        f"   first review failed: {fmt_rate(group.first_review_failed)}"
        f"   capped: {fmt_rate(group.capped)}"
        f"   verification failed: {fmt_rate(group.verification_failed)}",
    ]
    if not group.failures:
        return [*lines, "  (no failures)"]
    return lines + [
        f"  {f.run_id}  {f.task or '-'}  {f.kind.value}  {f.locator}" for f in group.failures
    ]

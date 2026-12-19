"""``herdr-orq drain-patterns``: mine archived drain findings into deterministic rules.

Reads archived findings under ``<state_dir>/<flow>/archive/round-*/*.md`` (and
``archive/*.md`` when present), groups repeated findings by deterministic category (or a
normalized fallback key), and prints each pattern with a concrete check to promote it
into: a lint rule, a pyright type check, an import-linter contract or a regression test.
Read-only: nothing is written, and every sample is masked like the other reports.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import TYPE_CHECKING

from herdr_kit.cli.exit_codes import EXIT_OK
from herdr_kit.cli.orq_traces import state_root
from herdr_kit.orchestration.domain.drain_patterns import (
    DEFAULT_MIN_COUNT,
    ArchivedFinding,
    DrainPatternsReport,
    mine_drain_patterns,
    parse_archived_finding,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

    from herdr_kit.cli.orq_report import SubParsers


def add_drain_patterns_parser(commands: SubParsers) -> None:
    """Register the ``drain-patterns`` subcommand on herdr-orq's subparsers."""
    parser = commands.add_parser(
        "drain-patterns",
        help="mine repeated archived drain findings and propose deterministic checks",
    )
    parser.add_argument("--flow", default=None, metavar="KEY", help="only this flow key")
    parser.add_argument(
        "--flow-state-dir",
        default=None,
        metavar="DIR",
        help="flow state root (default $XDG_STATE_HOME/herdr/flow)",
    )
    parser.add_argument(
        "--min",
        type=_positive,
        default=DEFAULT_MIN_COUNT,
        metavar="N",
        help=f"only patterns seen at least N times (default {DEFAULT_MIN_COUNT})",
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    parser.set_defaults(parent=".")


def run_drain_patterns(
    args: argparse.Namespace,
    out: Callable[[str], None] = print,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Load archived findings, mine patterns above ``--min`` and print text or JSON."""
    root = state_root(args, os.environ if environ is None else environ)
    findings = load_archived_findings(root, flow=args.flow)
    report = mine_drain_patterns(findings, min_count=args.min)
    if args.json:
        out(json.dumps(report.to_document(), indent=1, ensure_ascii=False))
    else:
        out(render_drain_patterns(report, flow=args.flow))
    return EXIT_OK


def load_archived_findings(root: Path, flow: str | None = None) -> tuple[ArchivedFinding, ...]:
    """Every archived finding under ``root``, optionally only one flow, sorted."""
    if not root.is_dir():
        return ()
    findings: list[ArchivedFinding] = []
    for flow_dir in _flow_dirs(root, flow):
        flow_name = flow_dir.relative_to(root).as_posix()
        archive = flow_dir / "archive"
        if not archive.is_dir():
            continue
        findings.extend(_read_markdown(flow_name, "archive", archive.glob("*.md")))
        for round_dir in _round_dirs(archive):
            findings.extend(_read_markdown(flow_name, round_dir.name, round_dir.glob("*.md")))
    return tuple(sorted(findings, key=lambda f: (f.flow, f.round_name, f.filename)))


def render_drain_patterns(report: DrainPatternsReport, *, flow: str | None = None) -> str:
    scope = f"flow {flow}" if flow else "all flows"
    if report.total_findings == 0:
        return f"herdr-orq drain-patterns: no archived findings ({scope})"
    if not report.patterns:
        return (
            f"herdr-orq drain-patterns: {report.total_findings} finding(s) in {scope}, "
            f"no repeated pattern at min {report.min_count}"
        )
    lines = [
        f"herdr-orq drain-patterns: {report.total_findings} finding(s) in {scope}, "
        f"{len(report.patterns)} pattern(s) at min {report.min_count}"
    ]
    for pattern in report.patterns:
        flows = ", ".join(pattern.flows) or "-"
        severities = ", ".join(pattern.severities) or "-"
        lines += [
            f"  {pattern.count}x  [{pattern.category}] {pattern.key}  "
            f"flows: {flows}  severities: {severities}",
            f"    sample: {pattern.sample}",
            f"    promote {pattern.suggestion.kind}: {pattern.suggestion.rule_hint} "
            f"- {pattern.suggestion.rationale}",
        ]
    return "\n".join(lines)


def _flow_dirs(root: Path, flow: str | None) -> list[Path]:
    if flow is not None:
        candidate = root / flow
        try:
            candidate.resolve().relative_to(root.resolve())
        except OSError, ValueError:
            return []
        return [candidate] if candidate.is_dir() else []
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    return sorted(p for p in entries if p.is_dir() and not p.name.startswith("."))


def _round_dirs(archive: Path) -> list[Path]:
    """Every archived batch: rounds (``round-N``, ``rN``), resets (``reset-<stamp>``) and
    late issues (``issues``). Reset and late findings are often the unresolved ones."""
    try:
        entries = list(archive.iterdir())
    except OSError:
        return []
    batches = [path for path in entries if path.is_dir() and not path.name.startswith(".")]
    return sorted(batches, key=lambda path: path.name)


def _read_markdown(flow: str, round_name: str, paths: Iterable[Path]) -> list[ArchivedFinding]:
    findings: list[ArchivedFinding] = []
    for path in sorted(paths, key=lambda p: p.name):
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        findings.append(parse_archived_finding(flow, round_name, path.name, content))
    return findings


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

"""``herdr-orq eval-traces``: deterministic checks over the flows' ``events.jsonl``.

Run it from the repository root, before and after you touch a skill, a CLAUDE.md or the model::

    herdr-orq eval-traces                         # fixtures + local cases, then every real flow
    herdr-orq eval-traces --strict --max-commands 120
    herdr-orq eval-traces --capture KEY --case-id fix-dirty-close --out evals/local/traces.jsonl

It reads the flow state and the cases files and writes nothing, except ``--capture``, which
appends one case to a git-ignored file. The exit code is ``14`` when a flow fails a check or a
case does not give what it expects (``--strict`` also counts ``n/d``), else ``0``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast, get_args

from herdr_kit.adapters.fs_flow_state import read_flow_events
from herdr_kit.adapters.process import run_process
from herdr_kit.adapters.trace_case_file import append_trace_case, load_trace_cases
from herdr_kit.cli.exit_codes import EXIT_CHECK_FAILED, EXIT_OK, EXIT_USAGE
from herdr_kit.cli.orq_traces import state_root
from herdr_kit.flow.domain.trace_cases import (
    TraceCaseError,
    case_from_events,
    verify_cases,
)
from herdr_kit.flow.domain.trace_checks import (
    CHECK_IDS,
    DEFAULT_MAX_COMMANDS,
    DEFAULT_MAX_TOKENS,
    Budget,
    CheckResult,
    Status,
    run_checks,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

    from herdr_kit.cli.orq_report import SubParsers
    from herdr_kit.flow.domain.events import FlowEvent
    from herdr_kit.flow.domain.trace_cases import CaseOutcome

DEFAULT_CASES = (Path("evals/fixtures/traces.jsonl"), Path("evals/local/traces.jsonl"))
"""Public synthetic fixtures, and the git-ignored local cases (each one a past manual fix)."""
_STATUSES = frozenset(get_args(Status.__value__))


def add_eval_traces_parser(commands: SubParsers) -> None:
    parser = commands.add_parser(
        "eval-traces", help="deterministic checks over the flows' events.jsonl (pytest-style)"
    )
    parser.add_argument(
        "--cases",
        action="append",
        default=None,
        metavar="FILE",
        help=f"trace cases JSONL (repeatable; default: {', '.join(map(str, DEFAULT_CASES))})",
    )
    parser.add_argument("--no-cases", action="store_true", help="skip the cases, check flows only")
    parser.add_argument("--no-flows", action="store_true", help="skip the real flows")
    parser.add_argument("--flow-state-dir", default=None, help="flow state root (default XDG)")
    parser.add_argument("--flow", default=None, help="only this flow key")
    parser.add_argument("--max-commands", type=int, default=DEFAULT_MAX_COMMANDS)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument("--strict", action="store_true", help="n/d (no data) counts as a failure")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    capture = parser.add_argument_group("capture a real flow as a local case")
    capture.add_argument("--capture", metavar="KEY", help="the flow key to turn into a case")
    capture.add_argument("--case-id", help="id of the new case (lowercase letters, digits, -)")
    capture.add_argument("--out", help="git-ignored cases file to append to")
    capture.add_argument(
        "--expect",
        action="append",
        default=[],
        metavar="CHECK=STATUS",
        help="what a check must say (default: what it says now, except n/d)",
    )
    capture.add_argument("--note", default="", help="why this case exists (the manual fix)")
    parser.set_defaults(parent=".")


def _failed(result: CheckResult, *, strict: bool) -> bool:
    return result.status == "fail" or (strict and result.status == "n/d")


def _parse_expect(raw: list[str]) -> dict[str, Status]:
    expect: dict[str, Status] = {}
    for item in raw:
        check, _, status = item.partition("=")
        if check not in CHECK_IDS or status not in _STATUSES:
            raise ValueError(
                f"bad --expect {item!r}: want CHECK=pass|fail|n/d, CHECK in {', '.join(CHECK_IDS)}"
            )
        expect[check] = cast("Status", status)
    return expect


def _is_git_ignored(path: Path) -> bool:
    parent = path.resolve().parent
    parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = run_process(["git", "check-ignore", "-q", "--", path.name], cwd=str(parent))
    except OSError:
        return False
    return proc.returncode == 0


def _capture(args: argparse.Namespace, logs: Mapping[str, list[FlowEvent]], budget: Budget) -> int:
    if not (args.case_id and args.out):
        print("herdr-orq: --capture needs --case-id and --out", file=sys.stderr)
        return EXIT_USAGE
    events = logs.get(args.capture)
    if not events:
        print(f"herdr-orq: no events for flow {args.capture!r}", file=sys.stderr)
        return EXIT_USAGE
    out = Path(args.out)
    if not _is_git_ignored(out):
        print(
            f"herdr-orq: {out} is not git-ignored; a real flow's events name your repositories, "
            "so a captured case belongs in evals/local/ (which .gitignore covers)",
            file=sys.stderr,
        )
        return EXIT_USAGE
    try:
        expect: dict[str, Status] = _parse_expect(args.expect)
        if not expect:
            expect = {r.check: r.status for r in run_checks(events, budget) if r.status != "n/d"}
        case = case_from_events(args.case_id, events, expect, note=args.note)
        append_trace_case(out, case)
    except (ValueError, OSError, TraceCaseError) as exc:
        print(f"herdr-orq: {exc}", file=sys.stderr)
        return EXIT_USAGE
    print(f"case {case.id}: {len(events)} event(s), expects {case.expect} -> {out}")
    return EXIT_OK


def _load_cases(args: argparse.Namespace) -> tuple[list[CaseOutcome], list[str]]:
    paths = (
        [Path(p) for p in args.cases] if args.cases else [p for p in DEFAULT_CASES if p.exists()]
    )
    outcomes: list[CaseOutcome] = []
    problems: list[str] = []
    for path in paths:
        try:
            outcomes += verify_cases(load_trace_cases(path))
        except (TraceCaseError, OSError) as exc:
            problems.append(f"{path}: {exc}")
    return outcomes, problems


def run_eval_traces(
    args: argparse.Namespace,
    out: Callable[[str], None] = print,
    environ: Mapping[str, str] | None = None,
) -> int:
    budget = Budget(args.max_commands, args.max_tokens)
    if budget.max_commands < 1 or budget.max_tokens < 1:
        print("herdr-orq: budgets must be at least 1", file=sys.stderr)
        return EXIT_USAGE
    logs = read_flow_events(state_root(args, os.environ if environ is None else environ))
    if args.capture is not None:
        return _capture(args, logs, budget)
    if args.flow is not None:
        logs = {key: events for key, events in logs.items() if key == args.flow}
    outcomes, problems = ([], []) if args.no_cases else _load_cases(args)
    flows = {} if args.no_flows else {k: run_checks(v, budget) for k, v in logs.items() if v}

    failing_cases = [o for o in outcomes if not o.ok]
    failing_flows = {
        key: [r for r in results if _failed(r, strict=args.strict)]
        for key, results in flows.items()
    }
    failing_flows = {key: rs for key, rs in failing_flows.items() if rs}
    document = _document(outcomes, problems, flows, args.strict)
    out(
        json.dumps(document, indent=2)
        if args.json
        else _render(outcomes, problems, flows, args.strict)
    )
    bad = bool(failing_cases or failing_flows or problems)
    return EXIT_CHECK_FAILED if bad else EXIT_OK


def _counts(results: list[CheckResult]) -> dict[str, int]:
    return {s: sum(r.status == s for r in results) for s in ("pass", "fail", "n/d")}


def _document(
    outcomes: list[CaseOutcome],
    problems: list[str],
    flows: Mapping[str, tuple[CheckResult, ...]],
    strict: bool,
) -> dict[str, object]:
    flat = [r for results in flows.values() for r in results]
    return {
        "strict": strict,
        "cases": [
            {"id": o.case.id, "source": o.case.source, "ok": o.ok, "mismatches": list(o.mismatches)}
            for o in outcomes
        ],
        "case_problems": problems,
        "flows": {key: [r.to_document() for r in results] for key, results in flows.items()},
        "flow_checks": _counts(flat),
    }


def _render(
    outcomes: list[CaseOutcome],
    problems: list[str],
    flows: Mapping[str, tuple[CheckResult, ...]],
    strict: bool,
) -> str:
    lines = ["eval-traces" + (" (strict: n/d fails)" if strict else "")]
    if outcomes or problems:
        bad = sum(not o.ok for o in outcomes)
        lines.append(
            f"cases: {len(outcomes)} case(s), {len(outcomes) - bad} as expected, {bad} not"
        )
        for outcome in outcomes:
            mark = "ok      " if outcome.ok else "MISMATCH"
            lines.append(f"  {mark} {outcome.case.id} ({outcome.case.source})")
            lines += [f"           {m}" for m in outcome.mismatches]
        lines += [f"  PROBLEM  {p}" for p in problems]
    if flows:
        flat = [r for results in flows.values() for r in results]
        counts = _counts(flat)
        lines.append(
            f"flows: {len(flows)} flow(s) with events; checks "
            f"pass {counts['pass']}, fail {counts['fail']}, n/d {counts['n/d']}"
        )
        for key, results in flows.items():
            cells = " ".join(f"{r.check}={r.status}" for r in results)
            lines.append(f"  {key}: {cells}")
            lines += [f"      {r.check}: {r.detail}" for r in results if _failed(r, strict=strict)]
    return "\n".join(lines)

"""``herdr-orq report [run-id | --all | --last N] [--json]``: what runs did, read-only.

Reads each run's ``state.json``, ``plan.json``, ``events.jsonl`` and ``report.md`` and
prints phase durations, task outcomes, backend fallbacks and verification attempts. A
single run (a run id, or the newest run when none is given) gets the full breakdown;
``--all`` and ``--last N`` get one line per run and the rates and means across them.
A figure the persisted files do not carry prints ``n/d``; ``--json`` prints ``null``.
Nothing is written and no agent, flow or herdr is touched.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.adapters.fs_flow_state import read_flow_events
from herdr_kit.adapters.fs_run_store import REPORT_FILE
from herdr_kit.adapters.gh_host import GhCliHost
from herdr_kit.cli.exit_codes import EXIT_OK
from herdr_kit.flow.domain.events import FlowActivity, summarize
from herdr_kit.orchestration.domain.reverts import WINDOW, RevertFigure, revert_rate
from herdr_kit.orchestration.domain.run import RunId, RunStateFormatError
from herdr_kit.orchestration.domain.run_report import (
    AggregateReport,
    AttemptReport,
    CallUsage,
    Rate,
    RunReport,
    TaskReport,
    UsageReport,
    aggregate,
    build_run_report,
)
from herdr_kit.planning.domain.plan import PlanFormatError
from herdr_kit.verification.application.ports import GitHostError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from herdr_kit.adapters.fs_run_store import FilesystemRunStore

ND = "n/d"
type MergedTitles = Callable[[str | None, int, str | None], list[str]]
UNREADABLE = (RunStateFormatError, PlanFormatError, ValueError, OSError)
PHASE_ORDER = (
    "planning",
    "planned",
    "dispatching",
    "waiting",
    "integrating",
    "verifying",
    "done",
    "failed",
    "cancelled",
)


# argparse exposes no public type for the object add_subparsers() returns.
type SubParsers = argparse._SubParsersAction[argparse.ArgumentParser]  # pyright: ignore[reportPrivateUsage]


def add_report_parser(commands: SubParsers) -> None:
    """Register the ``report`` subcommand on herdr-orq's subparsers."""
    report = commands.add_parser(
        "report", help="durations, outcomes and rates of one run, the last N or all of them"
    )
    which = report.add_mutually_exclusive_group()
    which.add_argument("run_id", nargs="?", help="a run id (default: the newest run)")
    which.add_argument("--all", action="store_true", help="every run, with aggregates")
    which.add_argument(
        "--last", type=_positive_int, metavar="N", help="the newest N runs, with aggregates"
    )
    report.add_argument("--parent", default=".", help="parent directory (default: .)")
    report.add_argument("--json", action="store_true", help="print one JSON object")
    report.add_argument(
        "--flows",
        action="store_true",
        help="also count what the flows' events.jsonl logs record (counts only, no text)",
    )
    report.add_argument(
        "--with-reverts",
        action="store_true",
        help="also print the revert rate of merged PRs (runs `gh pr list`; off by default)",
    )
    report.add_argument(
        "--reverts-repo",
        default=None,
        metavar="OWNER/REPO",
        help="repository for --with-reverts (default: the one in --parent)",
    )
    report.add_argument(
        "--flow-state-dir",
        default=None,
        help="flow state root for --flows (default $XDG_STATE_HOME/herdr/flow)",
    )


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1: {text!r}")
    return value


def flow_activity(args: argparse.Namespace, environ: Mapping[str, str]) -> FlowActivity | None:
    """The activity of every flow under the state root, only when ``--flows`` asked for it."""
    if not getattr(args, "flows", False):
        return None
    if args.flow_state_dir:
        root = Path(args.flow_state_dir)
    else:
        base = environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
        root = Path(base) / "herdr" / "flow"
    return summarize(read_flow_events(root))


def render_activity(activity: FlowActivity) -> str:
    return "\n".join(
        [
            f"flows ({activity.flows} with events, {activity.events} events; counts only):",
            f"  correction rounds sent: {activity.rounds_sent}   round caps: {activity.caps}",
            f"  deliveries asked: {activity.deliveries_asked}   "
            f"blocked: {activity.deliveries_blocked}   accepted: {activity.deliveries_accepted}",
            f"  owner actions (arm, reset, accept-delivery): {activity.owner_actions}",
            *_stage_lines(activity),
            *_outcome_lines(activity),
        ]
    )


def _outcome_lines(activity: FlowActivity) -> list[str]:
    """The flow outcome evals: review pass rates, the round cap, rounds and valid PRs."""
    o = activity.outcomes
    mean_rounds = f"{o.rounds_total / o.flows_with_rounds:.1f}" if o.flows_with_rounds else ND
    return [
        f"  reviews passed: {fmt_rate(Rate(o.reviews_passed, o.reviews))}   "
        f"blocked: {fmt_rate(Rate(o.reviews_blocked, o.reviews))}   "
        f"gate prompts failed: {fmt_rate(Rate(o.gate_errors, o.gate_calls))}",
        f"  flows passing their first review: "
        f"{fmt_rate(Rate(o.flows_first_review_passed, o.flows_reviewed))}",
        f"  flows that hit the round cap: {fmt_rate(Rate(o.flows_capped, o.flows_reviewed))}   "
        f"mean rounds (flows with rounds): {mean_rounds}",
        f"  valid PR delivered: {fmt_rate(Rate(o.flows_delivered, o.flows_asked_delivery))}   "
        f"PR refused at least once: "
        f"{fmt_rate(Rate(o.flows_delivery_blocked, o.flows_asked_delivery))}",
    ]


def _seconds_text(ms: float | None) -> str:
    return ND if ms is None else f"{ms / 1000:.1f}s"


def _stage_lines(activity: FlowActivity) -> list[str]:
    """Latency per stage (only stages with timed events) and the tokens backends reported."""
    lines = [
        f"  {stage.action} latency: mean {_seconds_text(stage.mean_ms)}, max "
        f"{_seconds_text(stage.max_ms)} ({stage.timed}/{stage.events} timed)"
        for stage in activity.stages
    ]
    if activity.input_tokens is None and activity.output_tokens is None:
        lines.append(f"  tokens: {ND} (no event carried a backend's token count)")
    else:
        lines.append(
            f"  tokens: in {activity.input_tokens if activity.input_tokens is not None else ND}, "
            f"out {activity.output_tokens if activity.output_tokens is not None else ND}"
        )
    return lines


def revert_figure(
    args: argparse.Namespace, merged_titles: MergedTitles | None
) -> RevertFigure | None:
    """The revert rate, only when ``--with-reverts`` asked for it (the only ``gh`` call)."""
    if not getattr(args, "with_reverts", False):
        return None
    fetch = merged_titles or GhCliHost().merged_pr_titles
    try:
        titles = fetch(args.reverts_repo, WINDOW, args.parent)
    except GitHostError as exc:
        return RevertFigure(WINDOW, error=str(exc).splitlines()[0][:200])
    return RevertFigure(WINDOW, rate=revert_rate(titles))


def render_reverts(figure: RevertFigure) -> str:
    if figure.rate is None:
        return f"revert rate: {ND} ({figure.error or 'no data'})"
    return (
        f"revert rate: {fmt_rate(figure.rate)} of the newest {figure.window} merged PRs "
        '(title heuristic: a PR titled Revert "<title>")'
    )


@dataclass(frozen=True, slots=True)
class Extras:
    """The opt-in sections appended to a report: flow event counts and the revert rate."""

    flows: FlowActivity | None = None
    reverts: RevertFigure | None = None

    def document(self) -> dict[str, object]:
        document: dict[str, object] = {}
        if self.flows is not None:
            document["flows"] = self.flows.to_document()
        if self.reverts is not None:
            document["reverts"] = self.reverts.to_document()
        return document

    def blocks(self) -> list[str]:
        blocks = [render_activity(self.flows)] if self.flows is not None else []
        return blocks + ([render_reverts(self.reverts)] if self.reverts is not None else [])


def run_report(
    store: FilesystemRunStore,
    args: argparse.Namespace,
    out: Callable[[str], None] = print,
    environ: Mapping[str, str] | None = None,
    merged_titles: MergedTitles | None = None,
) -> int:
    """Raises :class:`RunNotFoundError` for an unknown run id and the ``UNREADABLE``
    errors for a single run that cannot be read; ``--all``/``--last`` skip such runs."""
    extras = Extras(
        flow_activity(args, os.environ if environ is None else environ),
        revert_figure(args, merged_titles),
    )
    if args.all or args.last is not None:
        ids = store.list_ids()
        chosen = ids if args.all else ids[-args.last :]
        return _many(store, chosen, as_json=args.json, out=out, extras=extras)
    if args.run_id is None:
        ids = store.list_ids()
        if not ids:
            if args.json:
                out(json.dumps({"runs": [], **extras.document()}))
            else:
                out("herdr-orq: no runs yet")
                for block in extras.blocks():
                    out(block)
            return EXIT_OK
        run_id = ids[-1]
    else:
        run_id = RunId.parse(args.run_id)
    report = _load(store, run_id)
    if args.json:
        out(json.dumps({**report.to_document(), **extras.document()}, indent=1, ensure_ascii=False))
    else:
        out(render_run(report))
        for block in extras.blocks():
            out("")
            out(block)
    return EXIT_OK


def _load(store: FilesystemRunStore, run_id: RunId) -> RunReport:
    state = store.load(run_id)
    plan = store.load_plan(run_id)
    events = store.events(run_id)
    report_md: str | None
    try:
        report_md = (store.run_dir(run_id) / REPORT_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        report_md = None
    return build_run_report(state, plan, events, report_md)


def _many(
    store: FilesystemRunStore,
    ids: list[RunId],
    *,
    as_json: bool,
    out: Callable[[str], None],
    extras: Extras | None = None,
) -> int:
    reports: list[RunReport] = []
    skipped: dict[str, str] = {}
    for run_id in ids:
        try:
            reports.append(_load(store, run_id))
        except UNREADABLE as exc:
            skipped[str(run_id)] = str(exc)
    total = aggregate(reports)
    if as_json:
        document: dict[str, object] = {
            "runs": [report.to_document() for report in reports],
            "aggregate": total.to_document(),
            "skipped": skipped,
        }
        document.update(extras.document() if extras else {})
        out(json.dumps(document, indent=1, ensure_ascii=False))
        return EXIT_OK
    out(render_table(reports))
    for run_id, reason in skipped.items():
        out(f"{run_id}  unreadable: {reason}")
    out("")
    out(render_aggregate(total))
    for block in extras.blocks() if extras else []:
        out("")
        out(block)
    return EXIT_OK


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return ND
    total = round(seconds)
    days, rest = divmod(total, 86_400)
    hours, rest = divmod(rest, 3_600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours:02d}h {minutes:02d}m"
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def fmt_rate(rate: Rate) -> str:
    ratio = rate.ratio
    return ND if ratio is None else f"{rate.count}/{rate.of} ({ratio:.0%})"


def _yes_no(value: bool | None) -> str:
    return ND if value is None else ("yes" if value else "no")


def _first_time(repaired: bool | None) -> str:
    return ND if repaired is None else _yes_no(not repaired)


def _ordered(phases: Mapping[str, float]) -> list[tuple[str, float]]:
    rank = {name: i for i, name in enumerate(PHASE_ORDER)}
    return sorted(phases.items(), key=lambda item: (rank.get(item[0], len(rank)), item[0]))


def render_run(report: RunReport) -> str:
    backend = report.backend or ND
    if report.fallback.used:
        hops = ", ".join(
            f"{s.get('from', '?')}->{s.get('to', '?')} ({s.get('reason', ND)})"
            for s in report.fallback.switches
        )
        backend += f" (fallback: {hops or 'yes, switch not journaled'})"
    lines = [
        f"herdr-orq report: run {report.run_id}",
        f"  task: {report.task[:100] or ND}",
        f"  ticket: {report.ticket or '-'}",
        f"  final phase: {report.final_phase}   backend: {backend}",
        f"  duration: wall {fmt_duration(report.wall_s)}   active {fmt_duration(report.active_s)}"
        "   (active = wall minus time parked in done/failed/cancelled)",
        "  phases:",
    ]
    lines += [f"    {name:<12} {fmt_duration(secs)}" for name, secs in _ordered(report.phase_s)]
    if report.open_phase:
        lines.append(f"    {report.open_phase:<12} still open (not counted)")
    lines += [
        "  planning:",
        f"    valid first time: {_first_time(report.plan_repaired)}"
        f"   attempts: {ND if report.plan_attempts is None else report.plan_attempts}",
        f"    planning failures: {report.planning_failures}",
        "  tasks:",
    ]
    if not report.tasks:
        lines.append("    (none)")
    for task in report.tasks:
        where = f"{task.repo or ND}  {task.flow_key or task.branch or ND}"
        round_at_cap = ND if task.rounds_at_cap is None else task.rounds_at_cap
        cap = (
            f"capped x{task.capped_count} (round {round_at_cap})"
            if task.capped_count
            else "never capped"
        )
        rounds = ND if task.rounds is None else task.rounds
        lines.append(
            f"    {task.task_id}  {task.status or 'not dispatched'}  {where}  {cap}"
            f"  rounds {rounds}{_inferred(task)}"
            f"  time to PR {fmt_duration(task.time_to_pr_s)}  pr {task.pr_url or '-'}"
        )
    lines.append("  verification:")
    if not report.attempts:
        lines.append("    no attempt journaled")
    for attempt in report.attempts:
        lines.append(
            f"    #{attempt.number}  {attempt.verdict or 'unfinished'}"
            f"  {fmt_duration(attempt.duration_s)}"
            f"  integration ok: {_yes_no(attempt.integration_ok)}"
            f"  guard: {attempt.guard or ND}  E2E repair used: {_yes_no(attempt.e2e_repair)}"
        )
        lines += _attempt_details(attempt)
    if report.attempts:
        lines += [
            f"    first attempt passed: {_yes_no(report.first_attempt_passed)}"
            f"   passed without repair: {_yes_no(report.passed_without_repair)}",
            f"    merge conflict in report.md (last attempt): "
            f"{_yes_no(report.last_report_conflict)}",
        ]
    lines += _usage_lines(report.usage)
    lines.append(f"  human actions journaled: repoll x{report.repolls}, stop x{report.stops}")
    if report.gaps:
        lines.append("  not in this journal (n/d above):")
        lines += [f"    - {gap}" for gap in report.gaps]
    return "\n".join(lines)


def _inferred(task: TaskReport) -> str:
    return " (from the cap's text)" if task.rounds_source == "cap_detail" else ""


def _attempt_details(attempt: AttemptReport) -> list[str]:
    lines: list[str] = []
    failure = attempt.integration_failure
    if failure is not None:
        where = " ".join(f"{k}={v}" for k, v in failure.items() if k != "cause")
        lines.append(f"        integration failed: {failure.get('cause', ND)}  {where}".rstrip())
    e2e = attempt.e2e
    if e2e is not None:
        lines.append(
            f"        E2E: first run {e2e.get('first_run', ND)}"
            f", repair {e2e.get('repair', ND)}, final {e2e.get('final', ND)}"
        )
    return lines


def _usage_lines(usage: UsageReport | None) -> list[str]:
    if usage is None:
        return [f"  agent usage: {ND}"]
    lines = [f"  agent usage: {_usage_line(usage.total)}"]
    lines += [f"    {role:<12} {_usage_line(u)}" for role, u in usage.by_role.items()]
    return lines


def _usage_line(usage: CallUsage) -> str:
    tokens_in = ND if usage.input_tokens is None else f"{usage.input_tokens:,}"
    tokens_out = ND if usage.output_tokens is None else f"{usage.output_tokens:,}"
    cost = ND if usage.cost_usd is None else f"${usage.cost_usd:.4f}"
    return f"{usage.calls} call(s)  tokens in {tokens_in} / out {tokens_out}  cost {cost}"


def render_table(reports: list[RunReport]) -> str:
    if not reports:
        return "herdr-orq: no runs"
    rows = [("run", "phase", "wall", "active", "tasks", "verify", "fallback", "capped")]
    for report in reports:
        ok = sum(1 for t in report.tasks if t.status == "pr_open")
        rows.append(
            (
                report.run_id,
                report.final_phase,
                fmt_duration(report.wall_s),
                fmt_duration(report.active_s),
                f"{ok}/{len(report.tasks)} PR",
                f"{len(report.attempts)}x",
                "yes" if report.fallback.used else "no",
                "yes" if any(t.capped_count for t in report.tasks) else "no",
            )
        )
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\n".join(
        "  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip()
        for row in rows
    )


def render_aggregate(total: AggregateReport) -> str:
    phases = ", ".join(f"{n} {fmt_duration(s)}" for n, s in _ordered(total.phase_s_mean)) or ND
    statuses = ", ".join(f"{k} {v}" for k, v in sorted(total.tasks_by_status.items())) or ND
    finals = ", ".join(f"{k} {v}" for k, v in sorted(total.final_phases.items())) or ND
    rounds = ND if total.rounds_at_cap_mean is None else f"{total.rounds_at_cap_mean:.1f}"
    per_task = ND if total.rounds_mean is None else f"{total.rounds_mean:.1f}"
    lines = [
        f"aggregate over {total.runs} run(s):",
        f"  final phases: {finals}   done: {fmt_rate(total.done)}",
        f"  duration (mean): wall {fmt_duration(total.wall_s_mean)}"
        f"   active {fmt_duration(total.active_s_mean)}",
        f"  phases (mean): {phases}",
        f"  planning: failed runs {fmt_rate(total.planning_failed)}"
        f"   plan repaired {fmt_rate(total.plan_repaired)}",
        f"  backend fallback: {fmt_rate(total.fallback)}",
        f"  tasks: {total.tasks_total} ({statuses})",
        f"    capped at least once: {fmt_rate(total.tasks_capped)}   runs with a capped task: "
        f"{fmt_rate(total.runs_with_capped_task)}   mean round at cap: {rounds}"
        f"   mean time to PR: {fmt_duration(total.time_to_pr_s_mean)}",
        f"    rounds per task (mean): {per_task}   tasks that needed a correction round: "
        f"{fmt_rate(total.tasks_corrected)}",
        f"  verification: {total.attempts_total} attempt(s) over {total.runs_verified} run(s)",
        f"    first attempt passed: {fmt_rate(total.first_attempt_passed)}"
        f"   passed without repair: {fmt_rate(total.passed_without_repair)}",
        f"    runs verified more than once: {fmt_rate(total.reverified)}"
        f"   integration failed: {fmt_rate(total.integration_failed)}"
        f"   E2E repair used: {fmt_rate(total.e2e_repair)}",
        f"  agents: calls journaled in {fmt_rate(total.runs_with_calls)} runs ({total.agent_calls}"
        f" calls)   tokens per run (mean): in {_mean_int(total.input_tokens_mean)}"
        f" / out {_mean_int(total.output_tokens_mean)}   cost per run (mean): "
        f"{_dollars(total.cost_usd_mean)}   total {_dollars(total.cost_usd_total)}",
    ]
    if total.gaps:
        lines.append("  not in the journal (n/d above):")
        lines += [f"    - {gap}" for gap in total.gaps]
    return "\n".join(lines)


def _mean_int(value: float | None) -> str:
    return ND if value is None else f"{value:,.0f}"


def _dollars(value: float | None) -> str:
    return ND if value is None else f"${value:.4f}"

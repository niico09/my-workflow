"""What a finished (or running) herdr-orq run did, read back from what it persisted.

Pure analysis for ``herdr-orq report``: it takes a run's ``state.json``, ``plan.json``,
``events.jsonl`` journal and, when it exists, ``report.md``, and derives phase durations,
task outcomes, backend fallbacks and verification attempts. Nothing is invented: a figure
the data do not carry is ``None`` (printed ``n/d``), never an estimate. The gaps the
journal lacks are listed per run in ``gaps``.

Journals written before an event existed stay readable: each figure prefers the
dedicated event (``plan_attempts``, ``task_round``, ``integration_failed``,
``e2e_result``, ``agent_call``) and falls back to what the older events let one infer
(a capped task's detail, the guard summary, reaching ``verifying``), else it is ``None``.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from herdr_kit.orchestration.domain.run import TERMINAL_PHASES, RunPhase

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from herdr_kit.orchestration.domain.journal import JournalEntry
    from herdr_kit.orchestration.domain.run import RunState
    from herdr_kit.planning.domain.plan import Plan

Document = dict[str, object]

_CAPPED = "capped"
_REPAIR_ROUND_RAN = frozenset({"passed", "failed", "blocked"})
_NO_REPAIR_ROUND = frozenset({"not_needed", "not_run"})
_NOT_DISPATCHED = frozenset({None, "pending", "blocked"})
_CAP_ROUND = re.compile(r"round (\d+)")
_CONFLICT_TITLE = "merge conflict integrating"
_TERMINAL = frozenset(phase.value for phase in TERMINAL_PHASES)


def _parse_time(text: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return max(0.0, (end - start).total_seconds())


def _mean(values: Iterable[float]) -> float | None:
    items = list(values)
    return sum(items) / len(items) if items else None


def _int(text: str | None) -> int | None:
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def _float(text: str | None) -> float | None:
    try:
        return float(text) if text is not None else None
    except ValueError:
        return None


def _total(values: Iterable[int | float | None]) -> int | float | None:
    """Sum of what was reported; ``None`` when nothing was (never a made-up zero)."""
    reported = [v for v in values if v is not None]
    return sum(reported) if reported else None


@dataclass(frozen=True, slots=True)
class Rate:
    """``count`` of ``of`` cases; the ratio is ``None`` when nothing could be counted."""

    count: int
    of: int

    @property
    def ratio(self) -> float | None:
        return self.count / self.of if self.of else None

    def to_document(self) -> Document:
        ratio = self.ratio
        return {
            "count": self.count,
            "of": self.of,
            "rate": None if ratio is None else round(ratio, 4),
        }


@dataclass(frozen=True, slots=True)
class TaskReport:
    task_id: str
    repo: str | None
    branch: str | None
    status: str | None
    """``None`` when the run never dispatched the task."""
    flow_key: str | None
    pr_url: str | None
    capped_count: int
    """How many times the journal saw this task's flow hit the round cap."""
    rounds_at_cap: int | None
    """The round of the last cap the journal recorded, ``None`` when it never capped."""
    time_to_pr_s: float | None
    """From the first ``armed`` to the first ``pr_open`` in the journal."""
    rounds: int | None = None
    """Correction rounds the flow had when the journal last saw it."""
    rounds_source: str | None = None
    """``task_round`` (the dedicated event) or ``cap_detail`` (read from a cap's text)."""

    def to_document(self) -> Document:
        return {
            "task": self.task_id,
            "repo": self.repo,
            "branch": self.branch,
            "status": self.status,
            "flow_key": self.flow_key,
            "pr_url": self.pr_url,
            "capped_count": self.capped_count,
            "rounds_at_cap": self.rounds_at_cap,
            "rounds": self.rounds,
            "rounds_source": self.rounds_source,
            "time_to_pr_s": self.time_to_pr_s,
        }


@dataclass(frozen=True, slots=True)
class AttemptReport:
    """One ``verification_started`` .. ``verification`` stretch of the journal."""

    number: int
    started_at: str
    duration_s: float | None
    verdict: str | None
    """``None`` when the attempt never finished (interrupted)."""
    integration_ok: bool | None
    """Whether integration let the run reach ``verifying`` (``None`` while unfinished)."""
    guard: str | None
    """The guard's verdict, ``None`` when the attempt never reached it."""
    e2e_repair: bool | None
    """Whether the E2E agent needed its repair round; ``None`` without ``e2e_result`` or a
    guard summary."""
    integration_failure: Mapping[str, str] | None = None
    """The ``integration_failed`` event's detail (cause, repo, branch...), when journaled."""
    e2e: Mapping[str, str] | None = None
    """The ``e2e_result`` event's detail: first run, repair round and final verdict."""

    def to_document(self) -> Document:
        return {
            "attempt": self.number,
            "started_at": self.started_at,
            "duration_s": self.duration_s,
            "verdict": self.verdict,
            "integration_ok": self.integration_ok,
            "guard": self.guard,
            "e2e_repair": self.e2e_repair,
            "integration_failure": None
            if self.integration_failure is None
            else dict(self.integration_failure),
            "e2e": None if self.e2e is None else dict(self.e2e),
        }


@dataclass(frozen=True, slots=True)
class CallUsage:
    """What the ``agent_call`` events of one role (or all) say the backends reported."""

    calls: int
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    unreported: int
    """Calls whose backend reported no tokens at all."""

    def to_document(self) -> Document:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd,
            "calls_without_usage": self.unreported,
        }


@dataclass(frozen=True, slots=True)
class UsageReport:
    total: CallUsage
    by_role: Mapping[str, CallUsage]

    def to_document(self) -> Document:
        return {
            **self.total.to_document(),
            "by_role": {role: usage.to_document() for role, usage in self.by_role.items()},
        }


def _call_usage(details: Sequence[Mapping[str, str]]) -> CallUsage:
    tokens_in = [_int(d.get("input_tokens")) for d in details]
    tokens_out = [_int(d.get("output_tokens")) for d in details]
    cost = _total(_float(d.get("cost_usd")) for d in details)
    return CallUsage(
        calls=len(details),
        input_tokens=_as_int(_total(tokens_in)),
        output_tokens=_as_int(_total(tokens_out)),
        cost_usd=None if cost is None else float(cost),
        unreported=sum(i is None and o is None for i, o in zip(tokens_in, tokens_out, strict=True)),
    )


def _as_int(value: int | float | None) -> int | None:
    return None if value is None else int(value)


def _usage(stamped: Sequence[tuple[datetime, JournalEntry]]) -> UsageReport | None:
    calls = [entry.detail for _, entry in stamped if entry.kind == "agent_call"]
    if not calls:
        return None
    roles: dict[str, list[Mapping[str, str]]] = {}
    for detail in calls:
        roles.setdefault(detail.get("role", "unknown"), []).append(detail)
    return UsageReport(_call_usage(calls), {r: _call_usage(d) for r, d in roles.items()})


@dataclass(frozen=True, slots=True)
class Fallback:
    used: bool
    switches: tuple[Mapping[str, str], ...] = ()

    def to_document(self) -> Document:
        return {"used": self.used, "switches": [dict(switch) for switch in self.switches]}


@dataclass(frozen=True, slots=True)
class RunReport:
    run_id: str
    task: str
    ticket: str | None
    final_phase: str
    backend: str | None
    created_at: str
    wall_s: float | None
    """First to last journaled event."""
    active_s: float | None
    """Wall time minus the time spent in terminal phases (done, failed, cancelled)."""
    phase_s: Mapping[str, float]
    """Seconds spent in each phase the run left (a phase still open is not counted)."""
    open_phase: str | None
    """The non-terminal phase the run is still in, whose time is not counted."""
    planning_failures: int
    plan_repaired: bool | None
    """From the ``plan_attempts`` event; ``None`` when the journal has none."""
    plan_attempts: int | None
    fallback: Fallback
    tasks: tuple[TaskReport, ...]
    attempts: tuple[AttemptReport, ...]
    last_report_conflict: bool | None
    """Whether ``report.md`` (the last attempt) names a merge conflict; ``None`` without it."""
    repolls: int
    stops: int
    usage: UsageReport | None = None
    """``None`` when the journal has no ``agent_call`` event."""
    gaps: tuple[str, ...] = ()
    """What this run's journal lacks (shown as ``n/d``)."""

    @property
    def first_attempt_passed(self) -> bool | None:
        first = self.attempts[0] if self.attempts else None
        if first is None or first.verdict is None:
            return None
        return first.verdict == "passed"

    @property
    def passed_without_repair(self) -> bool | None:
        """The first verification passed and the E2E agent did not need its repair round."""
        first = self.attempts[0] if self.attempts else None
        if first is None or first.verdict is None:
            return None
        if first.verdict != "passed":
            return False
        return None if first.e2e_repair is None else not first.e2e_repair

    def to_document(self) -> Document:
        return {
            "run_id": self.run_id,
            "task": self.task,
            "ticket": self.ticket,
            "final_phase": self.final_phase,
            "backend": self.backend,
            "created_at": self.created_at,
            "wall_s": self.wall_s,
            "active_s": self.active_s,
            "phase_s": dict(self.phase_s),
            "open_phase": self.open_phase,
            "planning": {
                "failures": self.planning_failures,
                "attempts": self.plan_attempts,
                "repaired": self.plan_repaired,
            },
            "fallback": self.fallback.to_document(),
            "tasks": [task.to_document() for task in self.tasks],
            "verification": {
                "attempts": [attempt.to_document() for attempt in self.attempts],
                "first_attempt_passed": self.first_attempt_passed,
                "passed_without_repair": self.passed_without_repair,
                "last_report_conflict": self.last_report_conflict,
            },
            "repolls": self.repolls,
            "stops": self.stops,
            "usage": None if self.usage is None else self.usage.to_document(),
            "gaps": list(self.gaps),
        }


def build_run_report(
    state: RunState,
    plan: Plan | None,
    events: Sequence[JournalEntry],
    report_md: str | None = None,
) -> RunReport:
    """Everything the persisted files say about one run."""
    stamped = [(at, entry) for entry in events if (at := _parse_time(entry.at)) is not None]
    phase_s, open_phase = _phase_durations(state, stamped)
    wall = _seconds(stamped[0][0], stamped[-1][0]) if stamped else None
    idle = sum(secs for phase, secs in phase_s.items() if phase in _TERMINAL)
    attempts = _attempts(stamped)
    switches = tuple(dict(e.detail) for _, e in stamped if e.kind == "backend_switch")
    tasks = _tasks(state, plan, stamped)
    usage = _usage(stamped)
    planned = next((e.detail for _, e in reversed(stamped) if e.kind == "plan_attempts"), None)
    report = RunReport(
        run_id=str(state.run_id),
        task=_first_line(state.task),
        ticket=state.ticket,
        final_phase=state.phase.value,
        backend=state.backend,
        created_at=state.created_at,
        wall_s=wall,
        active_s=None if wall is None else max(0.0, wall - idle),
        phase_s=phase_s,
        open_phase=open_phase,
        planning_failures=sum(1 for _, e in stamped if e.kind == "planning_failed"),
        plan_repaired=None if planned is None else planned.get("repaired") == "yes",
        plan_attempts=None if planned is None else _int(planned.get("attempts")),
        fallback=Fallback(bool(switches) or state.fallback_activated_at is not None, switches),
        tasks=tasks,
        attempts=attempts,
        last_report_conflict=_conflict(report_md, attempts),
        repolls=sum(1 for _, e in stamped if e.kind == "repoll"),
        stops=sum(1 for _, e in stamped if e.kind == "stopped"),
        usage=usage,
    )
    return replace(report, gaps=_gaps(report, planned=bool(plan or state.plan_file)))


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0] if lines else ""


def _phase_durations(
    state: RunState, stamped: Sequence[tuple[datetime, JournalEntry]]
) -> tuple[dict[str, float], str | None]:
    """Seconds per phase from the ``transition`` events; the run starts in ``planning``."""
    start = stamped[0][0] if stamped else _parse_time(state.created_at)
    entered: list[tuple[datetime, str]] = []
    if start is not None:
        entered.append((start, RunPhase.PLANNING.value))
    entered.extend(
        (at, entry.detail["to"])
        for at, entry in stamped
        if entry.kind == "transition" and "to" in entry.detail
    )
    spent: dict[str, float] = {}
    for (since, phase), (until, _) in itertools.pairwise(entered):
        spent[phase] = spent.get(phase, 0.0) + max(0.0, (until - since).total_seconds())
    last = entered[-1][1] if entered else None
    return spent, last if last is not None and last not in _TERMINAL else None


@dataclass(frozen=True, slots=True)
class TaskRounds:
    """What a journal says about one task's correction rounds and round caps."""

    capped_count: int = 0
    """``task_status`` changes to ``capped``."""
    rounds_at_cap: int | None = None
    """The highest capped round: ``task_round`` events, else the caps' own text."""
    rounds: int | None = None
    """The final ``task_round`` (else its highest), else the round of a cap's text."""
    rounds_source: str | None = None
    """``task_round`` (the dedicated event), ``cap_detail`` (a cap's text) or ``None``."""


def task_rounds(events: Iterable[JournalEntry]) -> dict[str, TaskRounds]:
    """Rounds and caps of every task the ``task_status``/``task_round`` events name."""
    statuses: dict[str, list[Mapping[str, str]]] = {}
    round_events: dict[str, list[Mapping[str, str]]] = {}
    for entry in events:
        task_id = entry.detail.get("task")
        if entry.kind == "task_status" and task_id:
            statuses.setdefault(task_id, []).append(entry.detail)
        elif entry.kind == "task_round" and task_id:
            round_events.setdefault(task_id, []).append(entry.detail)
    known: dict[str, TaskRounds] = {}
    for task_id in dict.fromkeys([*statuses, *round_events]):
        own_rounds = round_events.get(task_id, [])
        capped = [d for d in statuses.get(task_id, []) if d.get("to") == "capped"]
        text_rounds = [
            int(match.group(1)) for d in capped if (match := _CAP_ROUND.search(d.get("detail", "")))
        ]
        event_rounds = [
            n
            for d in own_rounds
            if d.get("state") == _CAPPED and (n := _int(d.get("round"))) is not None
        ]
        at_cap = event_rounds or text_rounds
        rounds, source = _rounds_known(own_rounds, at_cap)
        known[task_id] = TaskRounds(len(capped), max(at_cap) if at_cap else None, rounds, source)
    return known


def _tasks(
    state: RunState, plan: Plan | None, stamped: Sequence[tuple[datetime, JournalEntry]]
) -> tuple[TaskReport, ...]:
    changes: dict[str, list[tuple[datetime, Mapping[str, str]]]] = {}
    for at, entry in stamped:
        task_id = entry.detail.get("task")
        if entry.kind == "task_status" and task_id:
            changes.setdefault(task_id, []).append((at, entry.detail))
    known = task_rounds(entry for _, entry in stamped)
    planned = {task.id: task for task in plan.tasks} if plan else {}
    ids = list(planned) or list(state.tasks)
    ids += [task_id for task_id in state.tasks if task_id not in ids]
    reports: list[TaskReport] = []
    for task_id in ids:
        record = state.tasks.get(task_id)
        task = planned.get(task_id)
        seen = changes.get(task_id, [])
        rounds = known.get(task_id, TaskRounds())
        armed = next((at for at, d in seen if d.get("to") == "armed"), None)
        opened = next((at for at, d in seen if d.get("to") == "pr_open"), None)
        reports.append(
            TaskReport(
                task_id=task_id,
                repo=task.repo if task else None,
                branch=task.branch if task else None,
                status=record.status.value if record else None,
                flow_key=record.flow_key if record else None,
                pr_url=record.pr_url if record else None,
                capped_count=rounds.capped_count,
                rounds_at_cap=rounds.rounds_at_cap,
                time_to_pr_s=_seconds(armed, opened),
                rounds=rounds.rounds,
                rounds_source=rounds.rounds_source,
            )
        )
    return tuple(reports)


def _rounds_known(
    events: Sequence[Mapping[str, str]], cap_rounds: Sequence[int]
) -> tuple[int | None, str | None]:
    """The task's rounds: the last ``task_round`` event, else a cap's own text."""
    numbers = [n for d in events if (n := _int(d.get("round"))) is not None]
    if numbers:
        final = [
            n for d in events if d.get("final") == "yes" and (n := _int(d.get("round"))) is not None
        ]
        return (final[-1] if final else max(numbers)), "task_round"
    if cap_rounds:
        return max(cap_rounds), "cap_detail"
    return None, None


@dataclass(slots=True)
class _Attempt:
    number: int
    started: datetime
    started_at: str
    ended: datetime | None = None
    verdict: str | None = None
    reached_verifying: bool = False
    guard: Mapping[str, str] | None = None
    integration_failure: Mapping[str, str] | None = None
    e2e: Mapping[str, str] | None = None


def _attempts(stamped: Sequence[tuple[datetime, JournalEntry]]) -> tuple[AttemptReport, ...]:
    attempts: list[_Attempt] = []
    for at, entry in stamped:
        if entry.kind == "verification_started":
            attempts.append(_Attempt(len(attempts) + 1, at, entry.at))
            continue
        if not attempts:
            continue
        current = attempts[-1]
        if current.ended is not None:
            continue  # the attempt is over; later events belong to the next one
        if entry.kind == "transition" and entry.detail.get("to") == RunPhase.VERIFYING.value:
            current.reached_verifying = True
        elif entry.kind == "guard":
            current.guard = entry.detail
        elif entry.kind == "integration_failed":
            current.integration_failure = entry.detail
        elif entry.kind == "e2e_result":
            current.e2e = entry.detail
        elif entry.kind == "verification":
            current.ended = at
            current.verdict = entry.detail.get("verdict")
    return tuple(_attempt_report(attempt) for attempt in attempts)


def _attempt_report(attempt: _Attempt) -> AttemptReport:
    finished = attempt.verdict is not None
    return AttemptReport(
        number=attempt.number,
        started_at=attempt.started_at,
        duration_s=_seconds(attempt.started, attempt.ended),
        verdict=attempt.verdict,
        integration_ok=(
            False
            if attempt.integration_failure is not None
            else (attempt.reached_verifying if finished else None)
        ),
        guard=attempt.guard.get("verdict") if attempt.guard else None,
        e2e_repair=_repair_used(attempt),
        integration_failure=attempt.integration_failure,
        e2e=attempt.e2e,
    )


def _repair_used(attempt: _Attempt) -> bool | None:
    """From ``e2e_result`` when journaled, else from the guard summary's rounds."""
    repair = attempt.e2e.get("repair") if attempt.e2e else None
    if repair in _REPAIR_ROUND_RAN:
        return True
    if repair in _NO_REPAIR_ROUND:
        return False
    rounds = attempt.guard.get("rounds") if attempt.guard else None
    return None if rounds is None else "repair" in rounds


def _conflict(report_md: str | None, attempts: Sequence[AttemptReport]) -> bool | None:
    if report_md is None or not attempts:
        return None
    return _CONFLICT_TITLE in report_md


def _gaps(report: RunReport, *, planned: bool) -> tuple[str, ...]:
    """What this run's journal does not say, in words (each is an ``n/d`` somewhere)."""
    gaps: list[str] = []
    if planned and report.plan_attempts is None:
        gaps.append(
            "plan valid first time vs repair: no plan_attempts event (journal written before it)"
        )
    dispatched = [t for t in report.tasks if t.status not in _NOT_DISPATCHED]
    if any(t.rounds_source != "task_round" for t in dispatched):
        gaps.append(
            "rounds per task: no task_round event for some task (journal written before it); "
            "only the round of a cap is known, from the capped task's detail"
        )
    if dispatched:
        gaps.append("why each round was sent: herdr-flow wait --json reports the round number only")
    finished = [a for a in report.attempts if a.verdict is not None]
    if any(a.integration_ok is False and a.integration_failure is None for a in finished):
        gaps.append(
            "integration failure cause: no integration_failed event for some attempt; only the "
            "last attempt's report.md can name a merge conflict"
        )
    if any(a.integration_ok and a.e2e is None and a.guard is None for a in finished):
        gaps.append(
            "E2E result of an attempt: no e2e_result event nor guard summary (journal written "
            "before them, or the attempt stopped before the E2E: stack or git failure)"
        )
    gaps += _usage_gaps(report.usage, expected=planned or bool(report.attempts))
    return tuple(gaps)


def _usage_gaps(usage: UsageReport | None, *, expected: bool) -> list[str]:
    if usage is None:
        return (
            ["tokens and costs: no agent_call event (journal written before it)"]
            if expected
            else []
        )
    gaps: list[str] = []
    if usage.total.input_tokens is None and usage.total.output_tokens is None:
        gaps.append(f"tokens: no backend reported any for the {usage.total.calls} call(s)")
    elif usage.total.unreported:
        gaps.append(f"tokens: {usage.total.unreported} call(s) reported none")
    if usage.total.cost_usd is None:
        gaps.append("cost: no backend reported one (claude states total_cost_usd, pi usage.cost)")
    return gaps


# --------------------------------------------------------------------------- #
# aggregates
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class AggregateReport:
    runs: int
    final_phases: Mapping[str, int]
    done: Rate
    wall_s_mean: float | None
    active_s_mean: float | None
    phase_s_mean: Mapping[str, float]
    planning_failed: Rate
    plan_repaired: Rate
    fallback: Rate
    tasks_total: int
    tasks_by_status: Mapping[str, int]
    tasks_capped: Rate
    runs_with_capped_task: Rate
    rounds_at_cap_mean: float | None
    time_to_pr_s_mean: float | None
    rounds_mean: float | None
    tasks_corrected: Rate
    runs_verified: int
    attempts_total: int
    first_attempt_passed: Rate
    passed_without_repair: Rate
    reverified: Rate
    integration_failed: Rate
    e2e_repair: Rate
    runs_with_calls: Rate
    agent_calls: int
    input_tokens_mean: float | None
    output_tokens_mean: float | None
    cost_usd_mean: float | None
    cost_usd_total: float | None
    gaps: tuple[str, ...] = field(default=())

    def to_document(self) -> Document:
        return {
            "runs": self.runs,
            "final_phases": dict(self.final_phases),
            "done": self.done.to_document(),
            "wall_s_mean": self.wall_s_mean,
            "active_s_mean": self.active_s_mean,
            "phase_s_mean": dict(self.phase_s_mean),
            "planning": {
                "failed_runs": self.planning_failed.to_document(),
                "repaired": self.plan_repaired.to_document(),
            },
            "fallback_runs": self.fallback.to_document(),
            "tasks": {
                "total": self.tasks_total,
                "by_status": dict(self.tasks_by_status),
                "capped": self.tasks_capped.to_document(),
                "runs_with_capped_task": self.runs_with_capped_task.to_document(),
                "rounds_at_cap_mean": self.rounds_at_cap_mean,
                "time_to_pr_s_mean": self.time_to_pr_s_mean,
                "rounds_mean": self.rounds_mean,
                "corrected": self.tasks_corrected.to_document(),
            },
            "verification": {
                "runs_verified": self.runs_verified,
                "attempts": self.attempts_total,
                "first_attempt_passed": self.first_attempt_passed.to_document(),
                "passed_without_repair": self.passed_without_repair.to_document(),
                "reverified_runs": self.reverified.to_document(),
                "integration_failed_attempts": self.integration_failed.to_document(),
                "e2e_repair_attempts": self.e2e_repair.to_document(),
            },
            "agents": {
                "runs_with_calls": self.runs_with_calls.to_document(),
                "calls": self.agent_calls,
                "input_tokens_mean_per_run": self.input_tokens_mean,
                "output_tokens_mean_per_run": self.output_tokens_mean,
                "cost_usd_mean_per_run": self.cost_usd_mean,
                "cost_usd_total": self.cost_usd_total,
            },
            "gaps": list(self.gaps),
        }


def aggregate(reports: Sequence[RunReport]) -> AggregateReport:
    """Rates and means over runs; each denominator counts only the cases with data."""
    tasks = [task for report in reports for task in report.tasks]
    attempts = [attempt for report in reports for attempt in report.attempts]
    finished = [attempt for attempt in attempts if attempt.verdict is not None]
    verified = [report for report in reports if report.first_attempt_passed is not None]
    repair_known = [report for report in reports if report.passed_without_repair is not None]
    with_tasks = [report for report in reports if report.tasks]
    # a cap's text only exists for capped tasks: averaging it would count the worst cases only
    counted = [t for t in tasks if t.rounds_source == "task_round"]
    usages = [report.usage for report in reports if report.usage is not None]
    costs = [u.total.cost_usd for u in usages if u.total.cost_usd is not None]
    gaps = tuple(dict.fromkeys(gap for report in reports for gap in report.gaps))
    phase_values: dict[str, list[float]] = {}
    for report in reports:
        for phase, secs in report.phase_s.items():
            phase_values.setdefault(phase, []).append(secs)
    return AggregateReport(
        runs=len(reports),
        final_phases=dict(Counter(report.final_phase for report in reports)),
        done=Rate(sum(r.final_phase == RunPhase.DONE.value for r in reports), len(reports)),
        wall_s_mean=_mean(r.wall_s for r in reports if r.wall_s is not None),
        active_s_mean=_mean(r.active_s for r in reports if r.active_s is not None),
        phase_s_mean={
            phase: mean for phase, v in phase_values.items() if (mean := _mean(v)) is not None
        },
        planning_failed=Rate(sum(r.planning_failures > 0 for r in reports), len(reports)),
        plan_repaired=Rate(
            sum(r.plan_repaired is True for r in reports),
            sum(r.plan_repaired is not None for r in reports),
        ),
        fallback=Rate(sum(r.fallback.used for r in reports), len(reports)),
        tasks_total=len(tasks),
        tasks_by_status=dict(Counter(task.status or "not dispatched" for task in tasks)),
        tasks_capped=Rate(sum(task.capped_count > 0 for task in tasks), len(tasks)),
        runs_with_capped_task=Rate(
            sum(any(t.capped_count > 0 for t in r.tasks) for r in with_tasks), len(with_tasks)
        ),
        rounds_at_cap_mean=_mean(t.rounds_at_cap for t in tasks if t.rounds_at_cap is not None),
        time_to_pr_s_mean=_mean(t.time_to_pr_s for t in tasks if t.time_to_pr_s is not None),
        rounds_mean=_mean(t.rounds for t in counted if t.rounds is not None),
        tasks_corrected=Rate(
            sum(t.rounds > 0 for t in counted if t.rounds is not None), len(counted)
        ),
        runs_verified=len(verified),
        attempts_total=len(attempts),
        first_attempt_passed=Rate(
            sum(r.first_attempt_passed is True for r in verified), len(verified)
        ),
        passed_without_repair=Rate(
            sum(r.passed_without_repair is True for r in repair_known), len(repair_known)
        ),
        reverified=Rate(sum(len(r.attempts) > 1 for r in verified), len(verified)),
        integration_failed=Rate(sum(a.integration_ok is False for a in finished), len(finished)),
        e2e_repair=Rate(
            sum(a.e2e_repair is True for a in attempts),
            sum(a.e2e_repair is not None for a in attempts),
        ),
        runs_with_calls=Rate(len(usages), len(reports)),
        agent_calls=sum(u.total.calls for u in usages),
        input_tokens_mean=_mean(
            u.total.input_tokens for u in usages if u.total.input_tokens is not None
        ),
        output_tokens_mean=_mean(
            u.total.output_tokens for u in usages if u.total.output_tokens is not None
        ),
        cost_usd_mean=_mean(costs),
        cost_usd_total=sum(costs) if costs else None,
        gaps=gaps,
    )

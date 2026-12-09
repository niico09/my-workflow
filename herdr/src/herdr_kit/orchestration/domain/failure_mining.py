"""What failed in past runs, grouped by the harness id that produced them.

Pure analysis for ``herdr-orq failures`` over each run's ``events.jsonl`` journal. A run's
harness is the ``harness`` of its ``agent_call`` entries; a run with none (journals written
before the field existed) is ``unknown``, and a run naming several is counted under each.

Failure kinds and where each is read from:

* ``planning_failed``: the run journaled at least one ``planning_failed`` event (runs);
* ``first_review_failed``: the task's rounds, read like ``herdr-orq report`` reads them
  (:func:`task_rounds`), are above 0: a correction round was sent, so its first review
  did not pass. Only tasks with ``task_round`` events count (older journals cannot tell);
* ``capped``: a ``task_status`` change to ``capped`` or an ``impossible`` event (tasks the
  journal names);
* ``verification_failed``: a ``verification`` event whose verdict is not ``passed``
  (finished attempts).

Only identifiers, paths and counts are kept: no error message, prompt or finding text,
and every string is passed through :func:`mask_secrets`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from herdr_kit.flow.domain.impossible import mask_secrets
from herdr_kit.orchestration.domain.run_report import Rate, task_rounds

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from herdr_kit.orchestration.domain.journal import JournalEntry

Document = dict[str, object]
UNKNOWN_HARNESS = "unknown"
_PASSED = "passed"


class FailureKind(StrEnum):
    PLANNING_FAILED = "planning_failed"
    FIRST_REVIEW_FAILED = "first_review_failed"
    CAPPED = "capped"
    VERIFICATION_FAILED = "verification_failed"


_KIND_ORDER = {kind: rank for rank, kind in enumerate(FailureKind)}


@dataclass(frozen=True, slots=True)
class RunJournal:
    """One run's id and its journal entries."""

    run_id: str
    events: Sequence[JournalEntry]


@dataclass(frozen=True, slots=True)
class Failure:
    run_id: str
    task: str | None
    """``None`` for a run-level failure (planning, verification)."""
    kind: FailureKind
    locator: str
    """Where to look: an ``IMPOSSIBLE/<task>.md`` or report path, a round, or a count."""

    def to_document(self) -> Document:
        return {
            "run_id": self.run_id,
            "task": self.task,
            "kind": self.kind.value,
            "locator": self.locator,
        }


@dataclass(frozen=True, slots=True)
class HarnessFailures:
    harness: str
    runs: int
    tasks: int
    """Tasks the journals name (``task_status``, ``task_round`` or ``impossible``)."""
    planning_failed: Rate
    """Runs with a ``planning_failed`` event, of all runs."""
    first_review_failed: Rate
    """Tasks that needed a correction round, of the tasks with ``task_round`` events."""
    capped: Rate
    """Capped tasks, of the tasks the journals name."""
    verification_failed: Rate
    """Verification attempts that did not pass, of the attempts that finished."""
    failures: tuple[Failure, ...]

    def to_document(self) -> Document:
        return {
            "harness": self.harness,
            "runs": self.runs,
            "tasks": self.tasks,
            "planning_failed": self.planning_failed.to_document(),
            "first_review_failed": self.first_review_failed.to_document(),
            "capped": self.capped.to_document(),
            "verification_failed": self.verification_failed.to_document(),
            "failures": [failure.to_document() for failure in self.failures],
        }


@dataclass(frozen=True, slots=True)
class FailureReport:
    groups: tuple[HarnessFailures, ...]
    """One per harness id, sorted by id."""

    def to_document(self) -> Document:
        return {"harnesses": [group.to_document() for group in self.groups]}


@dataclass(frozen=True, slots=True)
class _RunFailures:
    """One run's counts (numerators and denominators) and its failure items."""

    harnesses: tuple[str, ...]
    tasks: int
    reviewed: int
    attempts: int
    failures: tuple[Failure, ...]

    def count(self, kind: FailureKind) -> int:
        return sum(failure.kind is kind for failure in self.failures)


def harnesses_of(events: Iterable[JournalEntry]) -> tuple[str, ...]:
    """The distinct harness ids a run's ``agent_call`` entries name, else ``unknown``."""
    named = {
        harness
        for entry in events
        if entry.kind == "agent_call" and (harness := entry.detail.get("harness"))
    }
    return tuple(sorted(mask_secrets(h) for h in named)) or (UNKNOWN_HARNESS,)


def mine_failures(runs: Iterable[RunJournal], harness: str | None = None) -> FailureReport:
    """Group every run's failures by harness id; ``harness`` keeps only that group."""
    by_harness: dict[str, list[_RunFailures]] = {}
    for run in runs:
        mined = _mine_run(run)
        for harness_id in mined.harnesses:
            by_harness.setdefault(harness_id, []).append(mined)
    chosen = sorted(h for h in by_harness if harness is None or h == harness)
    return FailureReport(tuple(_group(h, by_harness[h]) for h in chosen))


def _group(harness: str, runs: Sequence[_RunFailures]) -> HarnessFailures:
    tasks = sum(run.tasks for run in runs)
    failures = sorted(
        (failure for run in runs for failure in run.failures),
        key=lambda f: (f.run_id, _KIND_ORDER[f.kind], f.task or ""),
    )
    return HarnessFailures(
        harness=harness,
        runs=len(runs),
        tasks=tasks,
        planning_failed=Rate(sum(r.count(FailureKind.PLANNING_FAILED) for r in runs), len(runs)),
        first_review_failed=Rate(
            sum(r.count(FailureKind.FIRST_REVIEW_FAILED) for r in runs),
            sum(r.reviewed for r in runs),
        ),
        capped=Rate(sum(r.count(FailureKind.CAPPED) for r in runs), tasks),
        verification_failed=Rate(
            sum(r.count(FailureKind.VERIFICATION_FAILED) for r in runs),
            sum(r.attempts for r in runs),
        ),
        failures=tuple(failures),
    )


def _mine_run(run: RunJournal) -> _RunFailures:
    rounds = task_rounds(run.events)
    impossible = {
        task: entry.detail.get("path", "-")
        for entry in run.events
        if entry.kind == "impossible" and (task := entry.detail.get("task"))
    }
    verdicts = [entry.detail for entry in run.events if entry.kind == "verification"]
    finished = [detail for detail in verdicts if detail.get("verdict")]
    planning = sum(entry.kind == "planning_failed" for entry in run.events)
    failures: list[Failure] = []

    def add(task: str | None, kind: FailureKind, locator: str) -> None:
        failures.append(
            Failure(
                run.run_id,
                None if task is None else mask_secrets(task),
                kind,
                mask_secrets(locator),
            )
        )

    if planning:
        add(None, FailureKind.PLANNING_FAILED, f"{planning} event(s)")
    reviewed = 0
    for task, known in rounds.items():
        if known.rounds_source == "task_round" and known.rounds is not None:
            reviewed += 1
            if known.rounds > 0:
                add(task, FailureKind.FIRST_REVIEW_FAILED, f"round {known.rounds}")
    for task in dict.fromkeys([*rounds, *impossible]):
        known = rounds.get(task)
        if task in impossible:
            add(task, FailureKind.CAPPED, impossible[task])
        elif known is not None and known.capped_count:
            at_cap = known.rounds_at_cap
            add(task, FailureKind.CAPPED, "-" if at_cap is None else f"round {at_cap}")
    for detail in finished:
        if detail.get("verdict") != _PASSED:
            add(None, FailureKind.VERIFICATION_FAILED, detail.get("report", "-"))
    return _RunFailures(
        harnesses=harnesses_of(run.events),
        tasks=len(dict.fromkeys([*rounds, *impossible])),
        reviewed=reviewed,
        attempts=len(finished),
        failures=tuple(failures),
    )

"""A herdr-orq run: its id, its phase machine and the state persisted between steps.

The phase machine is an explicit table (:data:`TRANSITIONS`): :func:`advance` is the
only way a phase changes, and terminal phases accept no event. Every ``with_*``/
``advance`` method returns a new :class:`RunState` stamped with the time of the change.

Terminal phases have two explicit ways out:

* ``REVERIFY``: a finished (``DONE``/``FAILED``) run whose every task has an open PR
  goes back to ``INTEGRATING`` to be verified again (:meth:`RunState.reverify` checks
  the PRs);
* ``REPOLL``: a ``FAILED`` run with a capped or failed task goes back to ``WAITING``
  so those tasks' flows are polled again, after a human decided on them
  (:meth:`RunState.repoll` checks there is one).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, cast

from herdr_kit.flow.domain.flow_key import slugify
from herdr_kit.orchestration.domain.schedule import FAILURES, TaskStatus

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

SCHEMA_VERSION = 1
MAX_ID_SLUG = 24
_RUN_ID_RE = re.compile(r"^\d{8}-\d{6}-[a-z0-9]+(?:-[a-z0-9]+)*$")

type Document = dict[str, object]


class RunStateFormatError(Exception):
    """A run state document has another schema version or an invalid shape."""


class IllegalTransition(Exception):  # noqa: N818 (the name describes the condition)
    """The event does not apply to the run's current phase."""


@dataclass(frozen=True, slots=True, order=True)
class RunId:
    """``YYYYMMDD-HHMMSS-<task slug>``: sorts by creation time and is a safe dir name."""

    value: str

    def __post_init__(self) -> None:
        if not _RUN_ID_RE.match(self.value):
            raise ValueError(f"not a run id: {self.value!r}")

    @classmethod
    def new(cls, now: datetime, task: str) -> RunId:
        slug = slugify(task)[:MAX_ID_SLUG].strip("-") or "run"
        return cls(f"{now.strftime('%Y%m%d-%H%M%S')}-{slug}")

    @classmethod
    def parse(cls, text: str) -> RunId:
        """Raises :class:`ValueError` for anything but a run id."""
        return cls(text)

    @property
    def token(self) -> str:
        """``HHMMSS`` of the creation time: the agent suffix stem of a run without
        ticket (see :mod:`herdr_kit.planning.domain.naming`)."""
        return self.value[9:15]

    def __str__(self) -> str:
        return self.value


class RunPhase(StrEnum):
    PLANNING = "planning"
    PLANNED = "planned"
    DISPATCHING = "dispatching"
    WAITING = "waiting"
    INTEGRATING = "integrating"
    VERIFYING = "verifying"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RunEvent(StrEnum):
    PLANNED = "planned"
    DISPATCH_STARTED = "dispatch_started"
    DISPATCHED = "dispatched"
    TASKS_READY = "tasks_ready"
    """Every task's flow has an open pull request."""
    INTEGRATED = "integrated"
    VERIFIED = "verified"
    REVERIFY = "reverify"
    """Verify a finished run again (its integration and E2E), on the owner's request."""
    REPOLL = "repoll"
    """Re-check a failed run's capped/failed tasks, on the owner's request."""
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_PHASES = frozenset({RunPhase.DONE, RunPhase.FAILED, RunPhase.CANCELLED})
REVERIFIABLE = frozenset({RunPhase.DONE, RunPhase.FAILED})
"""Terminal phases a run can leave to be verified again."""

_HAPPY_PATH: dict[tuple[RunPhase, RunEvent], RunPhase] = {
    (RunPhase.PLANNING, RunEvent.PLANNED): RunPhase.PLANNED,
    (RunPhase.PLANNED, RunEvent.DISPATCH_STARTED): RunPhase.DISPATCHING,
    (RunPhase.DISPATCHING, RunEvent.DISPATCHED): RunPhase.WAITING,
    (RunPhase.WAITING, RunEvent.TASKS_READY): RunPhase.INTEGRATING,
    (RunPhase.INTEGRATING, RunEvent.INTEGRATED): RunPhase.VERIFYING,
    (RunPhase.VERIFYING, RunEvent.VERIFIED): RunPhase.DONE,
    **{(phase, RunEvent.REVERIFY): RunPhase.INTEGRATING for phase in REVERIFIABLE},
    (RunPhase.FAILED, RunEvent.REPOLL): RunPhase.WAITING,
    (RunPhase.FAILED, RunEvent.CANCELLED): RunPhase.CANCELLED,
}
TRANSITIONS: Mapping[tuple[RunPhase, RunEvent], RunPhase] = {
    **_HAPPY_PATH,
    **{
        (phase, event): target
        for phase in RunPhase
        if phase not in TERMINAL_PHASES
        for event, target in (
            (RunEvent.FAILED, RunPhase.FAILED),
            (RunEvent.CANCELLED, RunPhase.CANCELLED),
        )
    },
}
"""Every legal ``(phase, event) -> phase``; any non-terminal phase can fail or be
cancelled; terminal phases have no way out but ``REVERIFY`` and ``REPOLL``, and a
failed run can still be cancelled (it would otherwise stay resumable)."""


def advance(phase: RunPhase, event: RunEvent) -> RunPhase:
    """Raises :class:`IllegalTransition` when ``event`` does not apply to ``phase``."""
    try:
        return TRANSITIONS[phase, event]
    except KeyError:
        raise IllegalTransition(
            f"event {event.value!r} does not apply to a {phase.value!r} run"
        ) from None


@dataclass(frozen=True, slots=True)
class TaskRecord:
    """What a run knows about one planned task's flow."""

    status: TaskStatus = TaskStatus.PENDING
    flow_key: str | None = None
    """The herdr-flow key (``repo@branch``) once dispatched."""
    agent_suffix: str | None = None
    base: str | None = None
    """The branch its PR targets (a stacked parent's branch, or the repo's base)."""
    pr_url: str | None = None
    detail: str | None = None
    """Why it is capped, failed or blocked."""

    def to_document(self) -> Document:
        return {
            "status": self.status.value,
            "flow_key": self.flow_key,
            "agent_suffix": self.agent_suffix,
            "base": self.base,
            "pr_url": self.pr_url,
            "detail": self.detail,
        }

    @classmethod
    def from_document(cls, document: object) -> TaskRecord:
        """Raises ``KeyError``/``TypeError``/``ValueError`` for an invalid record."""
        root = _object(document)
        return cls(
            status=TaskStatus(_str(root["status"])),
            flow_key=_optional_str(root.get("flow_key")),
            agent_suffix=_optional_str(root.get("agent_suffix")),
            base=_optional_str(root.get("base")),
            pr_url=_optional_str(root.get("pr_url")),
            detail=_optional_str(root.get("detail")),
        )


@dataclass(frozen=True, slots=True)
class RunState:
    run_id: RunId
    parent: str
    task: str
    ticket: str | None
    phase: RunPhase
    created_at: str
    updated_at: str
    explore: bool = False
    plan_file: str | None = None
    """The plan, relative to the run directory, once planned."""
    backend: str | None = None
    """The LLM backend in use (the one that answered last)."""
    fallback_activated_at: str | None = None
    tasks: Mapping[str, TaskRecord] = field(default_factory=dict[str, TaskRecord])
    """``task id -> record`` for every planned task, once dispatch started."""
    error: str | None = None
    """The last failure, kept until the step that failed succeeds."""

    @classmethod
    def start(  # noqa: PLR0913 (every field a new run needs)
        cls,
        run_id: RunId,
        parent: str,
        task: str,
        ticket: str | None,
        now: datetime,
        *,
        explore: bool = False,
    ) -> RunState:
        stamp = now.isoformat()
        return cls(run_id, parent, task, ticket, RunPhase.PLANNING, stamp, stamp, explore)

    def advance(self, event: RunEvent, at: datetime) -> RunState:
        return replace(self, phase=advance(self.phase, event), updated_at=at.isoformat())

    def reverify(self, at: datetime) -> RunState:
        """Reopen a finished run for verification.

        Raises:
            IllegalTransition: the run is not finished, or a task has no open PR (it
                failed before integration: there is nothing to verify).
        """
        missing = [t for t, r in self.tasks.items() if r.status is not TaskStatus.PR_OPEN]
        if missing or not self.tasks:
            detail = ", ".join(f"{t} is {self.tasks[t].status.value}" for t in sorted(missing))
            raise IllegalTransition(
                f"run {self.run_id} cannot be verified: {detail or 'it has no tasks'}"
            )
        return self.advance(RunEvent.REVERIFY, at)

    def repoll(self, at: datetime) -> RunState:
        """Reopen a failed run to poll its capped and failed tasks again; clears the error.

        Raises:
            IllegalTransition: the run is not ``FAILED``, or no task is capped or failed
                (it failed its verification: there is nothing to re-check).
        """
        if not self.has_failed_tasks():
            raise IllegalTransition(f"run {self.run_id} has no capped or failed task to re-check")
        return replace(self.advance(RunEvent.REPOLL, at), error=None)

    def has_failed_tasks(self) -> bool:
        """Whether a task is capped or failed (what :meth:`repoll` re-checks)."""
        return any(r.status in FAILURES for r in self.tasks.values())

    def with_plan(self, plan_file: str, backend: str, at: datetime) -> RunState:
        return replace(
            self, plan_file=plan_file, backend=backend, error=None, updated_at=at.isoformat()
        )

    def with_error(self, error: str | None, at: datetime) -> RunState:
        """Record the last failure; ``None`` clears it once the step succeeded."""
        return replace(self, error=error, updated_at=at.isoformat())

    def with_fallback(self, backend: str, at: datetime) -> RunState:
        """Record the switch to ``backend``; the first activation time is kept."""
        return replace(
            self,
            backend=backend,
            fallback_activated_at=self.fallback_activated_at or at.isoformat(),
            updated_at=at.isoformat(),
        )

    def with_tasks(self, tasks: Mapping[str, TaskRecord], at: datetime) -> RunState:
        return replace(self, tasks=dict(tasks), updated_at=at.isoformat())

    def statuses(self) -> dict[str, TaskStatus]:
        return {task_id: record.status for task_id, record in self.tasks.items()}

    def to_document(self) -> Document:
        return {
            "schema_version": SCHEMA_VERSION,
            "run_id": str(self.run_id),
            "parent": self.parent,
            "task": self.task,
            "ticket": self.ticket,
            "phase": self.phase.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "explore": self.explore,
            "plan_file": self.plan_file,
            "backend": self.backend,
            "fallback_activated_at": self.fallback_activated_at,
            "tasks": {task_id: r.to_document() for task_id, r in self.tasks.items()},
            "error": self.error,
        }

    @classmethod
    def from_document(cls, document: object) -> RunState:
        """Raises :class:`RunStateFormatError` unless ``document`` is a current state."""
        try:
            root = _object(document)
            if root.get("schema_version") != SCHEMA_VERSION:
                raise RunStateFormatError(
                    f"unsupported schema_version {root.get('schema_version')!r}"
                )
            tasks = _object(root["tasks"])
            return cls(
                run_id=RunId.parse(_str(root["run_id"])),
                parent=_str(root["parent"]),
                task=_str(root["task"]),
                ticket=_optional_str(root["ticket"]),
                phase=RunPhase(_str(root["phase"])),
                created_at=_str(root["created_at"]),
                updated_at=_str(root["updated_at"]),
                explore=root["explore"] is True,
                plan_file=_optional_str(root["plan_file"]),
                backend=_optional_str(root["backend"]),
                fallback_activated_at=_optional_str(root["fallback_activated_at"]),
                tasks={k: TaskRecord.from_document(v) for k, v in tasks.items()},
                error=_optional_str(root["error"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RunStateFormatError(f"invalid run state: {exc}") from exc


def _object(value: object) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise TypeError("expected an object")
    return cast("Mapping[str, object]", value)


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"expected a string, got {value!r}")
    return value


def _optional_str(value: object) -> str | None:
    return None if value is None else _str(value)

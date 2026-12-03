"""In-memory fakes for the orchestration ports, and a scripted fallback runner factory."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from herdr_kit.adapters.pid_run_holders import RunHeldError
from herdr_kit.orchestration.application.ports import (
    FlowState,
    FlowStatus,
    RunExistsError,
    RunNotFoundError,
)
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.shared.agent_fallback import FallbackRunner
from herdr_kit.shared.ports.herdr import HerdrError
from support.planning_fakes import ScriptedRunner

if TYPE_CHECKING:
    from collections.abc import Callable

    from herdr_kit.orchestration.application.ports import ArmRequest
    from herdr_kit.orchestration.domain.run import RunId, RunState
    from herdr_kit.planning.domain.plan import Plan
    from herdr_kit.shared.agent_fallback import BackendSwitch
    from herdr_kit.shared.ports.agent_runner import AgentRunner, AgentRunnerError


@dataclass
class InMemoryRunStore:
    states: dict[RunId, RunState] = field(default_factory=dict)
    reports: dict[RunId, str] = field(default_factory=dict)
    impossible: dict[tuple[RunId, str], str] = field(default_factory=dict)
    plans: dict[RunId, Plan] = field(default_factory=dict)
    journal: dict[RunId, list[JournalEntry]] = field(default_factory=dict)

    def create(self, state: RunState) -> None:
        if state.run_id in self.states:
            raise RunExistsError(str(state.run_id))
        self.states[state.run_id] = state
        self.journal[state.run_id] = [JournalEntry(state.created_at, "created")]

    def load(self, run_id: RunId) -> RunState:
        if run_id not in self.states:
            raise RunNotFoundError(f"no run {run_id}")
        return self.states[run_id]

    def save(self, state: RunState) -> None:
        self.states[state.run_id] = state

    def list_ids(self) -> list[RunId]:
        return sorted(self.states)

    def save_plan(self, run_id: RunId, plan: Plan) -> str:
        self.plans[run_id] = plan
        return "plan.json"

    def load_plan(self, run_id: RunId) -> Plan | None:
        return self.plans.get(run_id)

    def task_file(self, run_id: RunId, task_id: str) -> str:
        return f"/runs/{run_id}/tasks/{task_id}.md"

    def append_event(self, run_id: RunId, entry: JournalEntry) -> None:
        self.journal[run_id].append(entry)

    def events(self, run_id: RunId) -> list[JournalEntry]:
        return list(self.journal[run_id])

    def run_dir(self, run_id: RunId) -> PurePosixPath:
        return PurePosixPath("/runs") / str(run_id)

    def write_impossible(self, run_id: RunId, task_id: str, text: str) -> str:
        self.impossible[(run_id, task_id)] = text
        return f"{self.run_dir(run_id)}/IMPOSSIBLE/{task_id}.md"

    def write_report(self, run_id: RunId, text: str) -> str:
        self.reports[run_id] = text
        return f"{self.run_dir(run_id)}/report.md"

    def kinds(self, run_id: RunId) -> list[str]:
        return [e.kind for e in self.journal[run_id]]


@dataclass
class TickingClock:
    """A wall clock that advances one minute per reading."""

    current: datetime = field(default_factory=lambda: datetime(2026, 11, 27, 2, 15, tzinfo=UTC))

    def now(self) -> datetime:
        self.current += timedelta(minutes=1)
        return self.current


@dataclass
class FakeNotifier:
    broken: bool = False
    sent: list[tuple[str, str]] = field(default_factory=list)

    def notify(self, title: str, body: str) -> None:
        if self.broken:
            raise HerdrError("herdr is not running")
        self.sent.append((title, body))


@dataclass
class ScriptedRunners:
    """A :class:`RunnerFactory` over two scripted backends, like Claude with pi behind."""

    claude: list[str | AgentRunnerError] = field(default_factory=list)
    pi: list[str | AgentRunnerError] = field(default_factory=list)
    built_switched: list[bool] = field(default_factory=list)
    primary: ScriptedRunner = field(init=False)
    secondary: ScriptedRunner = field(init=False)

    def __post_init__(self) -> None:
        self.primary = ScriptedRunner(self.claude, "claude")
        self.secondary = ScriptedRunner(self.pi, "pi", path_denies=False)

    def __call__(
        self, on_switch: Callable[[BackendSwitch], None], *, fallback_active: bool
    ) -> AgentRunner:
        self.built_switched.append(fallback_active)
        return FallbackRunner(
            self.primary, self.secondary, on_switch=on_switch, switched=fallback_active
        )


DEVELOPING = FlowStatus(FlowState.DEVELOPING, 0)


def pr(url: str, round_: int = 1) -> FlowStatus:
    return FlowStatus(FlowState.PR_OPEN, round_, url)


CAPPED = FlowStatus(FlowState.CAPPED, 3)


@dataclass
class FakeFlowGateway:
    """Scripted herdr-flow: per key, what ``arm`` raises and what each ``poll`` answers.

    A key's last poll answer repeats; a key without answers is still developing.
    """

    arm_errors: dict[str, Exception] = field(default_factory=dict[str, Exception])
    polls: dict[str, list[FlowStatus | Exception]] = field(
        default_factory=dict[str, list[FlowStatus | Exception]]
    )
    armed: list[ArmRequest] = field(default_factory=list)
    polled: list[str] = field(default_factory=list)
    on_arm: Callable[[ArmRequest], None] | None = None
    down_errors: dict[str, Exception] = field(default_factory=dict[str, Exception])
    downed: list[tuple[str, bool]] = field(default_factory=list[tuple[str, bool]])

    def arm(self, request: ArmRequest) -> None:
        self.armed.append(request)
        if self.on_arm is not None:
            self.on_arm(request)
        error = self.arm_errors.get(request.key)
        if error is not None:
            raise error

    def down(self, key: str, *, keep_state: bool) -> None:
        self.downed.append((key, keep_state))
        error = self.down_errors.get(key)
        if error is not None:
            raise error

    def poll(self, key: str) -> FlowStatus:
        self.polled.append(key)
        answers = self.polls.get(key) or [DEVELOPING]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


@dataclass
class ManualClock:
    """A monotonic clock that only moves when the code under test sleeps."""

    current: float = 0.0
    sleeps: list[float] = field(default_factory=list)
    interrupt_after: int | None = None
    """Raise KeyboardInterrupt on this sleep (1-based), like a Ctrl-C while waiting."""

    def monotonic(self) -> float:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if self.interrupt_after is not None and len(self.sleeps) >= self.interrupt_after:
            raise KeyboardInterrupt
        self.current += seconds


@dataclass
class FakeRunHolders:
    """Which herdr-orq process holds each run; ``stubborn`` pids ignore the interrupt.

    ``on_exit`` runs when a holder honours the interrupt, like its own cleanup saving
    the run before it exits.
    """

    pids: dict[str, int] = field(default_factory=dict[str, int])
    stubborn: set[int] = field(default_factory=set[int])
    interrupted: list[int] = field(default_factory=list[int])
    waited: list[tuple[int, float]] = field(default_factory=list[tuple[int, float]])
    on_exit: Callable[[], None] | None = None
    claimed: list[str] = field(default_factory=list[str])
    released: list[str] = field(default_factory=list[str])

    def claim(self, run_id: RunId) -> None:
        if str(run_id) in self.pids:
            raise RunHeldError(f"run {run_id} is held by pid {self.pids[str(run_id)]}")
        self.claimed.append(str(run_id))

    def release(self, run_id: RunId) -> None:
        self.released.append(str(run_id))

    def holder(self, run_id: RunId) -> int | None:
        return self.pids.get(str(run_id))

    def interrupt(self, pid: int) -> None:
        self.interrupted.append(pid)

    def wait_gone(self, pid: int, timeout_s: float) -> bool:
        self.waited.append((pid, timeout_s))
        if pid in self.stubborn:
            return False
        if self.on_exit is not None:
            self.on_exit()
        return True

"""Ports the orchestration use cases depend on; adapters implement them."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from herdr_kit.orchestration.domain.journal import JournalEntry
    from herdr_kit.orchestration.domain.run import RunId, RunState
    from herdr_kit.planning.domain.plan import Plan


class RunExistsError(Exception):
    """A run with this id already exists."""


class RunNotFoundError(Exception):
    """No run with this id exists under the parent."""


class RunStore(Protocol):
    """Every run of one parent: its state, plan, task files and journal.

    Writes of the state and the plan are atomic: a crash leaves the previous version.
    Reads raise ``RunStateFormatError``/``PlanFormatError`` for files that cannot be
    trusted.
    """

    def create(self, state: RunState) -> None:
        """Persist a new run and journal its creation. Raises :class:`RunExistsError`."""
        ...

    def load(self, run_id: RunId) -> RunState:
        """Raises :class:`RunNotFoundError`."""
        ...

    def save(self, state: RunState) -> None: ...

    def list_ids(self) -> list[RunId]:
        """Ids of every run, oldest first."""
        ...

    def save_plan(self, run_id: RunId, plan: Plan) -> str:
        """Persist the plan with its contract and one task file per task (replacing a
        previous plan's); return the plan file's name relative to the run."""
        ...

    def load_plan(self, run_id: RunId) -> Plan | None:
        """The run's plan, ``None`` before planning succeeded."""
        ...

    def task_file(self, run_id: RunId, task_id: str) -> str:
        """Absolute path of the task's Markdown (brief + shared contract) that
        :meth:`save_plan` wrote, for ``herdr-flow arm --task-file``."""
        ...

    def write_impossible(self, run_id: RunId, task_id: str, text: str) -> str:
        """Write ``IMPOSSIBLE/<task-id>.md`` under the run and return its absolute path."""
        ...

    def append_event(self, run_id: RunId, entry: JournalEntry) -> None: ...

    def events(self, run_id: RunId) -> list[JournalEntry]:
        """The journal, oldest first."""
        ...


# --------------------------------------------------------------------------- #
# herdr-flow, as the dispatcher sees it
# --------------------------------------------------------------------------- #


class FlowGatewayError(Exception):
    """herdr-flow refused a command, failed, or could not be run."""


class FlowAlreadyArmedError(FlowGatewayError):
    """``arm`` refused because the flow's agents are already alive."""


@dataclass(frozen=True, slots=True)
class ArmRequest:
    key: str
    """Flow key ``repo@branch``."""
    task_file: str
    """Markdown task the developer receives after the flow contract."""
    base: str | None
    """PR base branch; ``None`` keeps herdr-flow's default."""
    agent_suffix: str
    trust_repository: bool = False
    """Grant herdr's Git trust to the repository while creating the worktree. herdr
    remembers it for the repository (not only this worktree), so it is opt-in."""


class FlowState(StrEnum):
    DEVELOPING = "developing"
    PR_OPEN = "pr_open"
    CAPPED = "capped"


@dataclass(frozen=True, slots=True)
class FlowStatus:
    state: FlowState
    round: int
    pr_url: str | None = None


class FlowGateway(Protocol):
    """Arms flows and checks on them; never blocks for longer than one command."""

    def arm(self, request: ArmRequest) -> None:
        """Raises :class:`FlowAlreadyArmedError` when the agents are alive, and
        :class:`FlowGatewayError` for any other failure."""
        ...

    def poll(self, key: str) -> FlowStatus:
        """Where the flow stands right now. Raises :class:`FlowGatewayError`."""
        ...

    def down(self, key: str, *, keep_state: bool) -> None:
        """Close the flow's agents and its watcher; ``keep_state`` keeps its round and
        inbox (resumable), otherwise they are reset. Idempotent: a flow with nothing
        alive is already down. Raises :class:`FlowGatewayError`."""
        ...


# --------------------------------------------------------------------------- #
# The herdr-orq process working on a run
# --------------------------------------------------------------------------- #


class RunHolders(Protocol):
    """Which live herdr-orq process works on a run, and how to stop it like a Ctrl-C."""

    def holder(self, run_id: RunId) -> int | None:
        """The pid of the live process holding ``run_id``; ``None`` when none does
        (never ran, exited, or a stale record of a pid now reused by another process)."""
        ...

    def interrupt(self, pid: int) -> None:
        """Send it SIGINT: it saves the run and cleans up as on Ctrl-C."""
        ...

    def wait_gone(self, pid: int, timeout_s: float) -> bool:
        """Whether ``pid`` exited within ``timeout_s`` seconds."""
        ...

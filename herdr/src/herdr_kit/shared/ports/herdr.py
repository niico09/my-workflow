"""Port to the herdr terminal multiplexer: agents, workspaces, worktrees, panes, alerts.

The protocols are split by concern so a use case depends only on the calls it makes;
:class:`HerdrClient` is the union an adapter implements.

Calls whose failure is part of the caller's flow (prompting or starting an agent,
closing a pane) return a :class:`CommandOutcome`. Calls whose failure leaves the caller
nothing to do raise :class:`HerdrError`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class HerdrError(Exception):
    """herdr refused a command or is not reachable."""


@dataclass(frozen=True, slots=True)
class CommandOutcome:
    """Result of a herdr command whose failure the caller handles itself."""

    returncode: int
    detail: str
    """herdr's stderr (else stdout), stripped; the reason when the command failed."""

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@dataclass(frozen=True, slots=True)
class AgentInfo:
    """What ``herdr agent get`` reports about one agent."""

    agent_status: str | None
    status: str | None
    completion_seq: object
    """Opaque counter herdr bumps on every finished turn; only compared for equality."""

    @property
    def effective_status(self) -> str | None:
        """``agent_status``, else the older ``status`` field."""
        return self.agent_status or self.status


@dataclass(frozen=True, slots=True)
class AgentEntry:
    """One row of ``herdr agent list``."""

    name: str | None
    pane_id: str | None


@dataclass(frozen=True, slots=True)
class Workspace:
    workspace_id: str
    label: str | None


@dataclass(frozen=True, slots=True)
class Worktree:
    branch: str | None
    path: str | None
    is_linked: bool


@dataclass(frozen=True, slots=True)
class OpenedWorktree:
    """A worktree herdr opened (or created) as a workspace of its own."""

    workspace_id: str
    path: str
    root_pane_id: str


@dataclass(frozen=True, slots=True)
class Pane:
    pane_id: str
    agent: str | None
    label: str | None
    tab_id: str | None


class AgentControl(Protocol):
    def agent_exists(self, name: str) -> bool:
        """Whether a live agent has this name (``agent get`` succeeds)."""
        ...

    def agent_info(self, name: str) -> AgentInfo | None:
        """The agent's state, or ``None`` when it is gone or unreadable."""
        ...

    def list_agents(self) -> list[AgentEntry]:
        """Every live agent of the session. Raises :class:`HerdrError`."""
        ...

    def start_agent(self, name: str, kind: str, pane_id: str) -> CommandOutcome: ...

    def prompt_agent(self, name: str, text: str, timeout_ms: int) -> CommandOutcome:
        """Send one prompt and wait for the turn to finish (or ``timeout_ms``)."""
        ...


class WorkspaceControl(Protocol):
    def list_workspaces(self) -> list[Workspace]:
        """Raises :class:`HerdrError`."""
        ...

    def close_workspace(self, workspace_id: str) -> CommandOutcome: ...

    def list_worktrees(self, cwd: str) -> list[Worktree]:
        """Worktrees of the repository at ``cwd``. Raises :class:`HerdrError`."""
        ...

    def open_worktree(  # noqa: PLR0913 - mirrors the herdr CLI options one to one
        self,
        cwd: str,
        branch: str,
        label: str,
        *,
        create: bool,
        trust: bool,
        base: str | None = None,
    ) -> OpenedWorktree:
        """Open (or ``create``) the worktree for ``branch``. Raises :class:`HerdrError`.

        ``base`` is the ref a created branch starts from; without it herdr picks one."""
        ...


class PaneControl(Protocol):
    def get_pane(self, pane_id: str) -> Pane | None:
        """The pane, or ``None`` when herdr does not know it or answers garbage."""
        ...

    def list_panes(self, workspace_id: str) -> list[Pane]:
        """Raises :class:`HerdrError`."""
        ...

    def split_pane(self, pane_id: str, direction: str, ratio: float, cwd: str) -> str:
        """Split without focusing; return the new pane id. Raises :class:`HerdrError`."""
        ...

    def rename_pane(self, pane_id: str, label: str) -> None:
        """Best effort: a failed rename is cosmetic and ignored."""
        ...

    def move_pane_to_new_tab(self, pane_id: str, workspace_id: str, label: str) -> tuple[str, str]:
        """Move into a new tab of ``workspace_id``; return ``(pane_id, tab_id)``.

        Raises :class:`HerdrError`.
        """
        ...

    def close_pane(self, pane_id: str) -> CommandOutcome: ...


class Notifier(Protocol):
    def notify(self, title: str, body: str) -> None:
        """Best effort desktop notification for the human; never raises."""
        ...


class HerdrClient(AgentControl, WorkspaceControl, PaneControl, Notifier, Protocol):
    """Everything herdr-flow asks of herdr."""

"""Port to the persistent state of flows (round counter, inbox, verdicts, delivery).

Split by consumer: :class:`FlowProgress` is the read side a waiter polls,
:class:`FlowOnboarding` the one-time first message to a flow's developer,
:class:`FlowNaming` the agent suffix every command resolves the flow's agents with.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from pathlib import Path


class FlowProgress(Protocol):
    """Read-only view of where one flow stands."""

    def round(self) -> int:
        """Correction rounds sent to the developer so far (0 before the first drain)."""
        ...

    def reviewed_round(self) -> int:
        """Last round whose review finished (any verdict); ``-1`` when none did."""
        ...

    def pending_count(self) -> int:
        """Findings waiting in the inbox."""
        ...

    def pr_url(self) -> str | None:
        """URL of the flow's pull request, once known."""
        ...

    def awaiting_pr(self) -> bool:
        """Whether a delivery was requested and its pull request is not seen yet."""
        ...

    def delivery_issue(self) -> str | None:
        """Why the discovered PR is not accepted as the delivery yet, ``None`` when it is."""
        ...

    def processed_hash(self) -> str | None:
        """Hash of the last diff the review cycle finished with."""
        ...

    def verdict(self, role: str, diff_hash: str) -> str | None:
        """``pass``/``fail`` a gate recorded for one diff, ``None`` when it has not."""
        ...


class FlowOnboarding(Protocol):
    """The task a flow was armed with and whether its developer was briefed."""

    def task(self) -> str | None:
        """Task text stored at arm time, ``None`` when the flow was armed without one."""
        ...

    def save_task(self, text: str | None) -> None:
        """Store the task, or clear it with ``None``."""
        ...

    def contract_sent(self) -> bool: ...

    def mark_contract_sent(self) -> None: ...


class FlowNaming(Protocol):
    """The explicit agent suffix a flow was armed with (``arm --agent-suffix``)."""

    def agent_suffix(self) -> str | None:
        """The persisted suffix, ``None`` when the flow uses its key's own suffix."""
        ...

    def save_agent_suffix(self, suffix: str | None) -> None:
        """Persist the suffix, or forget it with ``None``."""
        ...


class FlowState(FlowProgress, FlowOnboarding, FlowNaming, Protocol):
    """Everything the flow application services read or write for one flow key."""


class FlowStateStore(Protocol):
    def for_key(self, key: str) -> FlowState:
        """The state of flow ``key`` (it may not exist on disk yet)."""
        ...


class FlowTraceSink(Protocol):
    """Optional best-effort sink notified after a flow appends an event to ``events.jsonl``."""

    def on_event_recorded(self, flow_key: str, state_root: Path) -> None: ...

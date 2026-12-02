"""The first message a flow's developer receives: the flow contract, then its task.

``arm --task-file`` stores a task in the flow state; the watcher asks this service for
the developer's first message once the developer is idle. Without a task the message is
exactly the legacy contract plus an "answer ok" request; with one, the task follows the
contract so the developer starts working on it in that same turn.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from herdr_kit.shared.ports.flow_state import FlowOnboarding

PREFIX = "[Herdr flow]"
ACK_REQUEST = "Respondé solo 'ok' y terminá el turno."
TASK_HEADER = "=== task ==="


def first_developer_message(contract: str, task: str | None) -> str:
    """Compose the contract with the task, or with the ack request when there is none."""
    if task is None:
        return f"{PREFIX} {contract} {ACK_REQUEST}"
    return f"{PREFIX} {contract}\n\n{TASK_HEADER}\n{task}"


class DeveloperOnboarding:
    """Hands one flow's developer its contract (and task) exactly once."""

    def __init__(self, state: FlowOnboarding) -> None:
        self._state = state

    def claim_first_message(self, contract: str) -> str | None:
        """The first message to send, or ``None`` when it was already claimed.

        The flow is marked as briefed *before* the message is returned, so a send that
        fails or hangs is never retried into a second contract: the human sees the
        developer pane instead.
        """
        if self._state.contract_sent():
            return None
        self._state.mark_contract_sent()
        return first_developer_message(contract, self._state.task())

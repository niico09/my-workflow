"""The first message a flow's developer receives: the flow contract, then its task.

``arm --task-file`` stores a task in the flow state; the watcher asks this service for
the developer's first message once the developer is idle. Without a task the message is
exactly the legacy contract plus an "answer ok" request; with one, the task follows the
contract so the developer starts working on it in that same turn. Both texts come from
the harness.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from herdr_kit.harness.domain.harness import Harness
    from herdr_kit.shared.ports.flow_state import FlowOnboarding

ONBOARDING_TEMPLATES = ("flow.onboarding_ack", "flow.onboarding_task")
"""Every harness template the onboarding renders."""


def first_developer_message(contract: str, task: str | None, harness: Harness) -> str:
    """Compose the contract with the task, or with the ack request when there is none."""
    if task is None:
        return harness.render("flow.onboarding_ack", contract=contract)
    return harness.render("flow.onboarding_task", contract=contract, task=task)


class DeveloperOnboarding:
    """Hands one flow's developer its contract (and task) exactly once."""

    def __init__(self, state: FlowOnboarding, harness: Harness) -> None:
        harness.require(ONBOARDING_TEMPLATES)
        self._state = state
        self._harness = harness

    def claim_first_message(self, contract: str) -> str | None:
        """The first message to send, or ``None`` when it was already claimed.

        The flow is marked as briefed *before* the message is returned, so a send that
        fails or hangs is never retried into a second contract: the human sees the
        developer pane instead.
        """
        if self._state.contract_sent():
            return None
        self._state.mark_contract_sent()
        return first_developer_message(contract, self._state.task(), self._harness)

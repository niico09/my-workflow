"""DeveloperOnboarding: the contract, plus the armed task, reaches the developer once."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from support.harness import builtin_harness

from herdr_kit.flow.application.onboarding import DeveloperOnboarding
from herdr_kit.harness.domain.harness import Harness, HarnessError, HarnessId

CONTRACT = "Regla del flow: NO commitees."


@dataclass
class MemoryOnboarding:
    """In-memory FlowOnboarding."""

    stored_task: str | None = None
    sent: bool = False

    def task(self) -> str | None:
        return self.stored_task

    def save_task(self, text: str | None) -> None:
        self.stored_task = text

    def contract_sent(self) -> bool:
        return self.sent

    def mark_contract_sent(self) -> None:
        self.sent = True


def test_without_a_task_the_message_is_the_legacy_contract_and_ack_request() -> None:
    message = DeveloperOnboarding(MemoryOnboarding(), builtin_harness()).claim_first_message(
        CONTRACT
    )

    assert message == (
        "[Herdr flow] Regla del flow: NO commitees. Respondé solo 'ok' y terminá el turno."
    )


def test_with_a_task_the_contract_is_followed_by_the_task() -> None:
    state = MemoryOnboarding(stored_task="# Login\n\nAdd the login form.")

    message = DeveloperOnboarding(state, builtin_harness()).claim_first_message(CONTRACT)

    assert message == (
        "[Herdr flow] Regla del flow: NO commitees.\n\n=== task ===\n# Login\n\nAdd the login form."
    )


def test_the_first_message_is_claimed_exactly_once() -> None:
    state = MemoryOnboarding(stored_task="do it")
    onboarding = DeveloperOnboarding(state, builtin_harness())

    assert onboarding.claim_first_message(CONTRACT) is not None
    assert state.sent
    assert onboarding.claim_first_message(CONTRACT) is None


def test_an_already_briefed_flow_gets_nothing() -> None:
    assert (
        DeveloperOnboarding(MemoryOnboarding(sent=True), builtin_harness()).claim_first_message(
            CONTRACT
        )
        is None
    )


def test_a_harness_without_the_onboarding_templates_is_refused() -> None:
    empty = Harness(HarnessId("empty", "0", "0" * 12), {})

    with pytest.raises(HarnessError, match=r"flow\.onboarding_ack, flow\.onboarding_task"):
        DeveloperOnboarding(MemoryOnboarding(), empty)

"""FallbackRunner: switches to the secondary on quota only, and stays switched."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from herdr_kit.shared.agent_fallback import BackendSwitch, FallbackRunner
from herdr_kit.shared.ports.agent_runner import (
    AgentOutputInvalid,
    AgentQuotaExceeded,
    AgentRequest,
    AgentResult,
    AgentRunnerError,
    AgentUnavailable,
)

REQUEST = AgentRequest(prompt="plan", cwd="/parent")


@dataclass
class ScriptedRunner:
    name: str
    errors: list[AgentRunnerError | None] = field(default_factory=list)
    calls: int = 0
    path_denies: bool = True

    @property
    def backend(self) -> str:
        return self.name

    @property
    def supports_path_denies(self) -> bool:
        return self.path_denies

    def run(self, request: AgentRequest) -> AgentResult:
        self.calls += 1
        error = self.errors.pop(0) if self.errors else None
        if error is not None:
            raise error
        return AgentResult(text=f"from {self.name}", backend=self.name)


def test_the_primary_answers_while_it_can() -> None:
    primary, secondary = ScriptedRunner("claude"), ScriptedRunner("pi")
    runner = FallbackRunner(primary, secondary)

    assert runner.run(REQUEST).text == "from claude"
    assert runner.backend == "claude"
    assert secondary.calls == 0


def test_quota_on_the_primary_retries_the_same_request_on_the_secondary() -> None:
    switches: list[BackendSwitch] = []
    primary = ScriptedRunner("claude", [AgentQuotaExceeded("claude: usage limit")])
    secondary = ScriptedRunner("pi")
    runner = FallbackRunner(primary, secondary, on_switch=switches.append)

    assert runner.run(REQUEST).text == "from pi"
    assert runner.backend == "pi"
    assert runner.switched
    assert switches == [BackendSwitch("claude", "pi", "claude: usage limit")]


def test_the_switch_is_sticky_and_announced_once() -> None:
    switches: list[BackendSwitch] = []
    primary = ScriptedRunner("claude", [AgentQuotaExceeded("limit")])
    secondary = ScriptedRunner("pi")
    runner = FallbackRunner(primary, secondary, on_switch=switches.append)

    for _ in range(3):
        runner.run(REQUEST)

    assert primary.calls == 1
    assert secondary.calls == 3
    assert len(switches) == 1


@pytest.mark.parametrize(
    "error",
    [AgentRunnerError("overloaded"), AgentOutputInvalid("garbage"), AgentUnavailable("missing")],
)
def test_any_other_primary_error_propagates_without_switching(error: AgentRunnerError) -> None:
    secondary = ScriptedRunner("pi")
    runner = FallbackRunner(ScriptedRunner("claude", [error]), secondary)

    with pytest.raises(type(error)):
        runner.run(REQUEST)
    assert not runner.switched
    assert secondary.calls == 0


def test_a_quota_error_on_the_secondary_propagates() -> None:
    primary = ScriptedRunner("claude", [AgentQuotaExceeded("claude limit")])
    secondary = ScriptedRunner("pi", [AgentQuotaExceeded("pi limit")])

    with pytest.raises(AgentQuotaExceeded, match="pi limit"):
        FallbackRunner(primary, secondary).run(REQUEST)


def test_path_deny_support_is_the_active_backends() -> None:
    primary = ScriptedRunner("claude", [AgentQuotaExceeded("limit")])
    runner = FallbackRunner(primary, ScriptedRunner("pi", path_denies=False))

    assert runner.supports_path_denies
    runner.run(REQUEST)
    assert not runner.supports_path_denies


def test_a_runner_built_switched_goes_straight_to_the_secondary() -> None:
    switches: list[BackendSwitch] = []
    primary, secondary = ScriptedRunner("claude"), ScriptedRunner("pi", path_denies=False)
    runner = FallbackRunner(primary, secondary, on_switch=switches.append, switched=True)

    assert runner.run(REQUEST).text == "from pi"
    assert runner.backend == "pi"
    assert not runner.supports_path_denies
    assert primary.calls == 0
    assert switches == []

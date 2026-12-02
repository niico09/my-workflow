"""RecordingRunner reports each answered call and nothing else; the journal detail of a call."""

from __future__ import annotations

import pytest

from herdr_kit.orchestration.domain.journal import agent_call_detail
from herdr_kit.shared.ports.agent_runner import (
    AgentQuotaExceeded,
    AgentRequest,
    AgentResult,
    AgentUsage,
)
from herdr_kit.shared.recording_runner import RecordingRunner


class StubRunner:
    def __init__(self, result: AgentResult | Exception, *, denies: bool = False) -> None:
        self._result = result
        self._denies = denies

    @property
    def backend(self) -> str:
        return "stub"

    @property
    def supports_path_denies(self) -> bool:
        return self._denies

    def run(self, request: AgentRequest) -> AgentResult:
        del request
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


REQUEST = AgentRequest("prompt", "/repo")


def test_every_answer_is_reported_and_returned_untouched() -> None:
    seen: list[AgentResult] = []
    answer = AgentResult("ok", "claude", "opus", AgentUsage(10, 2, 0.5))

    result = RecordingRunner(StubRunner(answer, denies=True), seen.append)

    assert result.run(REQUEST) is answer
    assert seen == [answer]
    assert result.backend == "stub"
    assert result.supports_path_denies is True


def test_a_failed_call_is_not_reported_and_still_raises() -> None:
    seen: list[AgentResult] = []
    runner = RecordingRunner(StubRunner(AgentQuotaExceeded("quota")), seen.append)

    with pytest.raises(AgentQuotaExceeded):
        runner.run(REQUEST)
    assert seen == []


def test_the_journal_detail_has_what_the_backend_said_and_nothing_else() -> None:
    full = AgentResult("x", "claude", "opus", AgentUsage(100, 20, 0.25))
    bare = AgentResult("x", "pi", None, AgentUsage())

    assert agent_call_detail("planner", full) == {
        "role": "planner",
        "backend": "claude",
        "model": "opus",
        "input_tokens": "100",
        "output_tokens": "20",
        "cost_usd": "0.25",
    }
    assert agent_call_detail("e2e_agent", bare) == {"role": "e2e_agent", "backend": "pi"}

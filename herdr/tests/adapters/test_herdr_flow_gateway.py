"""HerdrFlowGateway: ``herdr-flow arm|wait`` as typed outcomes, over a fake process runner."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.herdr_flow_gateway import HerdrFlowGateway, locate_herdr_flow
from herdr_kit.adapters.process import ProcessResult
from herdr_kit.cli.exit_codes import EXIT_ALREADY_ARMED
from herdr_kit.orchestration.application.ports import (
    ArmRequest,
    FlowAlreadyArmedError,
    FlowGatewayError,
    FlowState,
    FlowStatus,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

KEY = "acme-be@acme-1-api"
REQUEST = ArmRequest(KEY, "/runs/r/tasks/t1.md", "main", "1t1")


@dataclass
class FakeProcess:
    results: list[ProcessResult | Exception]
    calls: list[tuple[list[str], float | None]] = field(default_factory=list)

    def __call__(
        self, argv: Sequence[str], *, cwd: str | None = None, timeout_s: float | None = None
    ) -> ProcessResult:
        self.calls.append((list(argv), timeout_s))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def gateway(*results: ProcessResult | Exception) -> tuple[HerdrFlowGateway, FakeProcess]:
    fake = FakeProcess(list(results))
    return HerdrFlowGateway(("herdr-flow",), runner=fake), fake


def wait_json(state: str, pr_url: str | None = None, round_: int = 1) -> str:
    payload: dict[str, object] = {"key": KEY, "until": "pr", "state": state, "round": round_}
    if pr_url:
        payload["pr_url"] = pr_url
    return json.dumps(payload)


def test_arm_passes_the_task_file_the_base_and_the_agent_suffix() -> None:
    flow, fake = gateway(ProcessResult(0, "armed", ""))

    flow.arm(REQUEST)

    argv, _timeout = fake.calls[0]
    assert argv == [
        "herdr-flow",
        "arm",
        KEY,
        "--task-file",
        "/runs/r/tasks/t1.md",
        "--agent-suffix",
        "1t1",
        "--base",
        "main",
    ]


def test_arm_without_base_lets_herdr_flow_choose() -> None:
    flow, fake = gateway(ProcessResult(0, "", ""))

    flow.arm(ArmRequest(KEY, "/t.md", None, "1t1"))

    assert "--base" not in fake.calls[0][0]


def test_an_already_armed_refusal_is_its_own_error() -> None:
    stderr = f"herdr-flow: {KEY}: flow already armed (be-1-1t1). Nothing was applied.\n"
    flow, _ = gateway(ProcessResult(EXIT_ALREADY_ARMED, "", stderr))

    with pytest.raises(FlowAlreadyArmedError, match="already armed"):
        flow.arm(REQUEST)


def test_already_armed_is_read_from_the_exit_code_not_the_message() -> None:
    stderr = f"herdr-flow: {KEY}: flow already armed (be-1-1t1). Nothing was applied.\n"
    flow, _ = gateway(ProcessResult(1, "", stderr))

    with pytest.raises(FlowGatewayError) as raised:
        flow.arm(REQUEST)

    assert not isinstance(raised.value, FlowAlreadyArmedError)


def test_arm_grants_repository_trust_only_when_asked() -> None:
    flow, fake = gateway(ProcessResult(0, "", ""), ProcessResult(0, "", ""))

    flow.arm(REQUEST)
    flow.arm(ArmRequest(KEY, "/t.md", None, "1t1", trust_repository=True))

    assert "--trust-repository" not in fake.calls[0][0]
    assert fake.calls[1][0][-1] == "--trust-repository"


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (ProcessResult(1, "", "herdr-flow: unknown repo\n"), "exit 1: herdr-flow: unknown repo"),
        (ProcessResult(5, "", "herdr-flow: herdr is not running\n"), "exit 5"),
    ],
)
def test_any_other_arm_failure_is_a_gateway_error(result: ProcessResult, message: str) -> None:
    flow, _ = gateway(result)

    with pytest.raises(FlowGatewayError, match=message) as caught:
        flow.arm(REQUEST)

    assert not isinstance(caught.value, FlowAlreadyArmedError)


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError("herdr-flow"), subprocess.TimeoutExpired("herdr-flow", 300)],
)
def test_a_command_that_cannot_run_is_a_gateway_error(error: Exception) -> None:
    flow, _ = gateway(error)

    with pytest.raises(FlowGatewayError, match="herdr-flow"):
        flow.arm(REQUEST)


def test_poll_checks_once_without_blocking() -> None:
    flow, fake = gateway(ProcessResult(7, wait_json("timeout", round_=0), ""))

    assert flow.poll(KEY) == FlowStatus(FlowState.DEVELOPING, 0)
    argv, _timeout = fake.calls[0]
    assert argv == ["herdr-flow", "wait", KEY, "--until", "pr", "--timeout", "0", "--json"]


def test_poll_reports_the_pr() -> None:
    url = "https://github.com/acme/acme-be/pull/7"
    flow, _ = gateway(ProcessResult(0, wait_json("reached", url, 2), ""))

    assert flow.poll(KEY) == FlowStatus(FlowState.PR_OPEN, 2, url)


def test_poll_reports_the_cap() -> None:
    flow, _ = gateway(ProcessResult(3, wait_json("capped", round_=3), ""))

    assert flow.poll(KEY) == FlowStatus(FlowState.CAPPED, 3)


@pytest.mark.parametrize(
    "result",
    [
        ProcessResult(1, "", "herdr-flow: no repo 'x'\n"),
        ProcessResult(0, "not json", ""),
        ProcessResult(0, json.dumps({"state": "reached"}), ""),
    ],
)
def test_poll_failures_and_unreadable_answers_are_gateway_errors(result: ProcessResult) -> None:
    flow, _ = gateway(result)

    with pytest.raises(FlowGatewayError):
        flow.poll(KEY)


def test_locate_prefers_the_script_next_to_the_running_entry_point(tmp_path: Path) -> None:
    bin_dir = tmp_path / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    script = bin_dir / "herdr-flow"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)

    found = locate_herdr_flow(entry_point=str(bin_dir / "herdr-orq"), path="")

    assert found == (str(script),)


def test_locate_falls_back_to_path(tmp_path: Path) -> None:
    script = tmp_path / "herdr-flow"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)

    found = locate_herdr_flow(entry_point=str(tmp_path / "elsewhere" / "x"), path=str(tmp_path))

    assert found == (str(script),)


def test_locate_without_any_herdr_flow_fails_clearly(tmp_path: Path) -> None:
    with pytest.raises(FlowGatewayError, match="herdr-flow not found"):
        locate_herdr_flow(entry_point=str(tmp_path / "x"), path=str(tmp_path))


def test_the_already_armed_code_is_the_one_herdr_flow_exits_with() -> None:
    from herdr_kit.adapters import herdr_flow_gateway  # noqa: PLC0415

    assert herdr_flow_gateway.EXIT_ALREADY_ARMED == EXIT_ALREADY_ARMED


def test_down_keeps_the_flow_state_when_asked() -> None:
    flows, fake = gateway(ProcessResult(0, "", ""))

    flows.down(KEY, keep_state=True)

    assert fake.calls[0][0] == ["herdr-flow", "down", KEY, "--keep-state"]


def test_down_without_keep_state_resets_the_flow() -> None:
    flows, fake = gateway(ProcessResult(0, "", ""))

    flows.down(KEY, keep_state=False)

    assert fake.calls[0][0] == ["herdr-flow", "down", KEY]


@pytest.mark.parametrize(
    "result", [ProcessResult(5, "", "herdr unreachable"), FileNotFoundError("herdr-flow")]
)
def test_a_failed_down_is_a_gateway_error(result: ProcessResult | Exception) -> None:
    flows, _ = gateway(result)

    with pytest.raises(FlowGatewayError, match="herdr-flow"):
        flows.down(KEY, keep_state=True)

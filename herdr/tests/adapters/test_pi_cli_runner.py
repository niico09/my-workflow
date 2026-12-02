"""PiCliRunner against a fake process: exact argv out, typed results and errors in.

``pi_success.jsonl`` is a recorded (sanitized) event stream; ``pi_quota.jsonl`` is
synthetic and says so in its first event.
"""

from __future__ import annotations

import json

import pytest
from support.agent_fakes import FakeCommandRunner, answering, fixture

from herdr_kit.adapters.pi_cli_runner import PiCliRunner
from herdr_kit.shared.ports.agent_runner import (
    AgentOutputInvalid,
    AgentPolicyUnsupported,
    AgentQuotaExceeded,
    AgentRequest,
    AgentRunnerError,
    AgentUnavailable,
    ToolPolicy,
)


def request(tools: ToolPolicy = ToolPolicy.NONE, denied: tuple[str, ...] = ()) -> AgentRequest:
    return AgentRequest(prompt="-starts with a dash", cwd="/repo", tools=tools, denied_paths=denied)


def assistant_event(**message: object) -> str:
    return json.dumps({"type": "message_end", "message": {"role": "assistant", **message}})


def test_runs_print_mode_with_json_events_and_the_prompt_after_the_option_terminator() -> None:
    fake = answering(fixture("pi_success.jsonl"))

    PiCliRunner(fake, timeout_s=30).run(request())

    call = fake.calls[0]
    assert call.argv[:4] == ["pi", "-p", "--mode", "json"]
    assert "--no-session" in call.argv
    assert "--no-mcp" in call.argv
    assert call.argv[-2:] == ["--", "-starts with a dash"]
    assert "--model" not in call.argv
    assert call.cwd == "/repo"
    assert call.timeout_s == 30


def test_a_model_pattern_is_passed_through() -> None:
    fake = answering(fixture("pi_success.jsonl"))

    PiCliRunner(fake, model="anthropic/*sonnet*").run(request())

    assert fake.argv[fake.argv.index("--model") + 1] == "anthropic/*sonnet*"


def test_no_tools_disables_every_tool() -> None:
    fake = answering(fixture("pi_success.jsonl"))

    PiCliRunner(fake).run(request(ToolPolicy.NONE))

    assert "--no-tools" in fake.argv
    assert "--tools" not in fake.argv


def test_read_only_allowlists_the_read_tools() -> None:
    fake = answering(fixture("pi_success.jsonl"))

    PiCliRunner(fake).run(request(ToolPolicy.READ_ONLY))

    assert fake.argv[fake.argv.index("--tools") + 1] == "read,grep,find,ls"


def test_read_only_with_denied_paths_is_refused_before_running() -> None:
    fake = answering(fixture("pi_success.jsonl"))

    with pytest.raises(AgentPolicyUnsupported, match="denied paths"):
        PiCliRunner(fake).run(request(ToolPolicy.READ_ONLY, denied=("*.p8",)))
    assert fake.calls == []


def test_parses_the_recorded_event_stream() -> None:
    result = PiCliRunner(answering(fixture("pi_success.jsonl"))).run(request())

    assert result.text == "ok"
    assert result.backend == "pi"
    assert result.model == "opencode-go/deepseek-v4.1-flash"
    assert result.usage.input_tokens == 40189
    assert result.usage.output_tokens == 3


def test_the_last_assistant_message_wins_and_noise_lines_are_ignored() -> None:
    stdout = "\n".join(
        [
            "extension banner, not json",
            assistant_event(content=[{"type": "text", "text": "draft"}], stopReason="toolUse"),
            assistant_event(
                content=[{"type": "text", "text": "final "}, {"type": "text", "text": "answer"}],
                stopReason="stop",
            ),
        ]
    )

    assert PiCliRunner(answering(stdout)).run(request()).text == "final answer"


def test_a_quota_error_message_is_a_quota_error() -> None:
    runner = PiCliRunner(answering(fixture("pi_quota.jsonl"), rc=1))

    with pytest.raises(AgentQuotaExceeded, match="rate limit exceeded"):
        runner.run(request())


def test_an_errored_turn_without_quota_words_is_a_plain_runner_error() -> None:
    stdout = assistant_event(content=[], stopReason="error", errorMessage="socket hang up")

    with pytest.raises(AgentRunnerError, match="socket hang up") as caught:
        PiCliRunner(answering(stdout)).run(request())
    assert type(caught.value) is AgentRunnerError


def test_a_failure_without_events_is_classified_from_stderr() -> None:
    with pytest.raises(AgentQuotaExceeded):
        PiCliRunner(answering("", rc=1, stderr="Error: 429 rate limited")).run(request())


def test_a_clean_exit_without_an_assistant_message_is_invalid_output() -> None:
    with pytest.raises(AgentOutputInvalid):
        PiCliRunner(answering('{"type": "agent_start"}')).run(request())


def test_a_missing_binary_is_unavailable() -> None:
    with pytest.raises(AgentUnavailable, match="pi"):
        PiCliRunner(FakeCommandRunner(missing_binary=True)).run(request())


def test_a_timeout_is_a_runner_error() -> None:
    with pytest.raises(AgentRunnerError, match="timed out after 7"):
        PiCliRunner(FakeCommandRunner(times_out=True), timeout_s=7).run(request())


def test_reports_whether_it_can_enforce_denied_paths() -> None:
    assert not PiCliRunner().supports_path_denies


def test_full_tools_keep_pi_defaults_and_mcp_off() -> None:
    fake = answering(fixture("pi_success.jsonl"))

    PiCliRunner(fake).run(request(ToolPolicy.FULL))

    assert "--tools" not in fake.argv
    assert "--no-tools" not in fake.argv
    assert "--no-mcp" in fake.argv


def test_full_tools_with_denied_paths_are_refused() -> None:
    fake = answering(fixture("pi_success.jsonl"))

    with pytest.raises(AgentPolicyUnsupported, match="denied paths"):
        PiCliRunner(fake).run(request(ToolPolicy.FULL, denied=("*.p8",)))
    assert fake.calls == []


def test_the_recorded_stream_has_no_cost_so_none_is_reported() -> None:
    result = PiCliRunner(answering(fixture("pi_success.jsonl"))).run(request())

    assert result.usage.cost_usd is None


def test_a_cost_the_message_reports_is_passed_through() -> None:
    usage = {"input": 10, "output": 2, "cost": {"input": 0.001, "total": 0.0042}}
    stdout = assistant_event(
        content=[{"type": "text", "text": "ok"}], stopReason="stop", usage=usage
    )

    result = PiCliRunner(answering(stdout)).run(request())

    assert result.usage.cost_usd == pytest.approx(0.0042)
    assert result.usage.input_tokens == 10

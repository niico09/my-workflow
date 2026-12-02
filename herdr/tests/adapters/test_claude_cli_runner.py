"""ClaudeCliRunner against a fake process: exact argv out, typed results and errors in.

``claude_success.json`` is a recorded (sanitized) envelope; the quota and overload
fixtures are synthetic and say so in their ``_fixture`` key.
"""

from __future__ import annotations

import json

import pytest
from support.agent_fakes import FakeCommandRunner, answering, fixture

from herdr_kit.adapters.claude_cli_runner import ClaudeCliRunner
from herdr_kit.shared.ports.agent_runner import (
    AgentOutputInvalid,
    AgentQuotaExceeded,
    AgentRequest,
    AgentRunnerError,
    AgentUnavailable,
    ToolPolicy,
)


def request(tools: ToolPolicy = ToolPolicy.NONE, denied: tuple[str, ...] = ()) -> AgentRequest:
    return AgentRequest(prompt="Summarize", cwd="/repo", tools=tools, denied_paths=denied)


def test_runs_print_mode_with_json_output_in_the_request_cwd() -> None:
    fake = answering(fixture("claude_success.json"))

    ClaudeCliRunner(fake, model="opus", timeout_s=60).run(request())

    call = fake.calls[0]
    assert call.argv[:3] == ["claude", "-p", "Summarize"]
    assert call.argv[3:7] == ["--model", "opus", "--output-format", "json"]
    assert "--no-session-persistence" in call.argv
    assert "--strict-mcp-config" in call.argv
    assert call.cwd == "/repo"
    assert call.timeout_s == 60


def test_no_tools_disables_every_builtin_tool() -> None:
    fake = answering(fixture("claude_success.json"))

    ClaudeCliRunner(fake).run(request(ToolPolicy.NONE))

    assert "--tools=" in fake.argv
    assert not any(arg.startswith("--allowedTools") for arg in fake.argv)


def test_read_only_allows_only_read_glob_grep_and_denies_everything_else() -> None:
    fake = answering(fixture("claude_success.json"))

    ClaudeCliRunner(fake).run(request(ToolPolicy.READ_ONLY, denied=("*.p8", ".env*")))

    assert "--tools=Read,Glob,Grep" in fake.argv
    assert "--allowedTools=Read,Glob,Grep" in fake.argv
    assert fake.argv[fake.argv.index("--permission-mode") + 1] == "dontAsk"
    assert "--disallowedTools=Read(**/*.p8),Read(**/.env*)" in fake.argv


def test_parses_the_recorded_success_envelope() -> None:
    result = ClaudeCliRunner(answering(fixture("claude_success.json"))).run(request())

    assert result.text == "ok"
    assert result.backend == "claude"
    assert result.model == "claude-haiku-5-5"
    assert result.usage.input_tokens == 2
    assert result.usage.output_tokens == 4


def test_a_quota_envelope_is_a_quota_error() -> None:
    runner = ClaudeCliRunner(answering(fixture("claude_quota.json"), rc=1))

    with pytest.raises(AgentQuotaExceeded, match="hit your limit"):
        runner.run(request())


def test_an_overloaded_envelope_is_transient_not_a_quota() -> None:
    runner = ClaudeCliRunner(answering(fixture("claude_overloaded.json"), rc=1))

    with pytest.raises(AgentRunnerError, match="Overloaded") as caught:
        runner.run(request())
    assert not isinstance(caught.value, AgentQuotaExceeded)


def test_an_error_subtype_without_quota_words_is_a_plain_runner_error() -> None:
    envelope = json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True})

    with pytest.raises(AgentRunnerError, match="error_max_turns") as caught:
        ClaudeCliRunner(answering(envelope, rc=1)).run(request())
    assert type(caught.value) is AgentRunnerError


def test_a_failure_without_envelope_is_classified_from_stderr() -> None:
    runner = ClaudeCliRunner(answering("", rc=1, stderr="Claude AI usage limit reached|1700000000"))

    with pytest.raises(AgentQuotaExceeded):
        runner.run(request())


@pytest.mark.parametrize("stdout", ["not json", "[]", '{"type": "result"}'])
def test_unparsable_success_output_is_invalid_output(stdout: str) -> None:
    with pytest.raises(AgentOutputInvalid):
        ClaudeCliRunner(answering(stdout)).run(request())


def test_a_missing_binary_is_unavailable() -> None:
    with pytest.raises(AgentUnavailable, match="claude"):
        ClaudeCliRunner(FakeCommandRunner(missing_binary=True)).run(request())


def test_a_timeout_is_a_runner_error() -> None:
    runner = ClaudeCliRunner(FakeCommandRunner(times_out=True), timeout_s=5)

    with pytest.raises(AgentRunnerError, match="timed out after 5"):
        runner.run(request())


def test_reports_whether_it_can_enforce_denied_paths() -> None:
    assert ClaudeCliRunner().supports_path_denies


def test_full_tools_are_refused_before_running() -> None:
    from herdr_kit.shared.ports.agent_runner import AgentPolicyUnsupported  # noqa: PLC0415

    fake = answering(fixture("claude_success.json"))

    with pytest.raises(AgentPolicyUnsupported, match="full tools"):
        ClaudeCliRunner(fake).run(request(ToolPolicy.FULL))
    assert fake.calls == []


def test_the_recorded_envelope_has_no_cost_so_none_is_reported() -> None:
    result = ClaudeCliRunner(answering(fixture("claude_success.json"))).run(request())

    assert result.usage.cost_usd is None


def test_a_cost_the_envelope_reports_is_passed_through_and_never_invented() -> None:
    envelope = json.loads(fixture("claude_success.json"))
    envelope["total_cost_usd"] = 0.0421

    result = ClaudeCliRunner(answering(json.dumps(envelope))).run(request())

    assert result.usage.cost_usd == pytest.approx(0.0421)

    envelope["total_cost_usd"] = "free"
    assert ClaudeCliRunner(answering(json.dumps(envelope))).run(request()).usage.cost_usd is None

"""The shared quota rule: quota and rate limits switch backends, overload never does."""

from __future__ import annotations

import pytest

from herdr_kit.adapters.agent_failures import agent_failure, is_quota_failure
from herdr_kit.shared.ports.agent_runner import AgentQuotaExceeded


@pytest.mark.parametrize(
    "detail",
    [
        "Claude AI usage limit reached|1700000000",
        "You've hit your limit · resets 5pm",
        "rate_limit_error: Number of requests exceeded",
        "429 Too Many Requests",
        "monthly quota exhausted",
    ],
)
def test_quota_phrases_are_quota_failures(detail: str) -> None:
    assert is_quota_failure(detail)


@pytest.mark.parametrize(
    "detail",
    [
        "API Error: 529 Overloaded",
        "503 service unavailable",
        "Overloaded, rate limit may apply",
        "error_max_turns",
        "",
    ],
)
def test_overload_and_other_failures_are_not_quota(detail: str) -> None:
    assert not is_quota_failure(detail)


def test_status_429_is_a_quota_failure_whatever_the_text() -> None:
    assert is_quota_failure("something odd", status=429)
    assert not is_quota_failure("something odd", status=500)


def test_the_error_names_the_backend_and_truncates_long_details() -> None:
    error = agent_failure("pi", "rate limit " + "x" * 2000)

    assert isinstance(error, AgentQuotaExceeded)
    assert str(error).startswith("pi: rate limit")
    assert len(str(error)) < 600

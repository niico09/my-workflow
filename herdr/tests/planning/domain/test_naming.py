"""Agent suffixes: ``<ticket number | run token><task id>``, deterministic and short."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from herdr_kit.planning.domain.naming import (
    RUN_TOKEN_LEN,
    agent_suffix,
    suffix_stem,
    ticket_number,
)


@pytest.mark.parametrize(
    ("ticket", "number"), [("ACME-123", "123"), ("acme-7", "7"), (" ABC-0042 ", "0042")]
)
def test_the_ticket_number_is_the_digits_after_the_key(ticket: str, number: str) -> None:
    assert ticket_number(ticket) == number


def test_a_ticket_without_number_is_refused() -> None:
    with pytest.raises(ValueError, match="KEY-123"):
        ticket_number("ACME")


def test_with_a_ticket_the_stem_is_its_number() -> None:
    assert suffix_stem("ACME-123", "021500") == "123"


def test_without_a_ticket_the_stem_is_the_run_token() -> None:
    assert suffix_stem(None, "021500") == "021500"


def test_the_run_token_has_a_fixed_length() -> None:
    with pytest.raises(ValueError, match=str(RUN_TOKEN_LEN)):
        suffix_stem(None, "12")


def test_the_suffix_joins_the_stem_and_the_dashless_task_id() -> None:
    assert agent_suffix("123", "t1") == "123t1"
    assert agent_suffix("123", "auth-api") == "123authapi"


@given(
    stem=st.from_regex(r"[a-z0-9]{1,6}", fullmatch=True),
    task_id=st.from_regex(r"[a-z0-9]+(-[a-z0-9]+)*", fullmatch=True),
)
def test_a_suffix_is_always_lowercase_alphanumeric(stem: str, task_id: str) -> None:
    suffix = agent_suffix(stem, task_id)

    assert suffix.isalnum()
    assert suffix == suffix.lower()
    assert suffix == agent_suffix(stem, task_id)

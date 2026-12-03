"""Delivery rules: OPEN PR, card key in the title, owner confirmation (pure domain)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from herdr_kit.flow.domain.delivery import (
    DeliveryIssue,
    ObservedPr,
    branch_key_message,
    check_delivery,
    key_in_title,
)
from herdr_kit.flow.domain.progress import FlowSnapshot, WaitTarget, evaluate

URL = "https://example.invalid/pr/45"


def check(
    *,
    state: str = "OPEN",
    title: str | None = "ACME-45: login",
    key: str | None = "ACME-45",
    accepted_url: str | None = None,
) -> DeliveryIssue | None:
    return check_delivery("demo@acme-45-login", ObservedPr(URL, state, title), key, accepted_url)


def test_an_open_pr_with_the_key_in_its_title_is_a_delivery() -> None:
    assert check() is None


def test_a_repo_without_a_key_does_not_check_the_title() -> None:
    assert check(key=None, title="whatever") is None
    assert check(key=None, title=None) is None


def test_a_title_without_the_key_is_refused_with_the_command_that_fixes_it() -> None:
    issue = check(title="login page")

    assert issue is not None
    assert issue.code == "title"
    assert f'gh pr edit {URL} --title "ACME-45: <resumen>"' in issue.message
    assert issue.notify


@pytest.mark.parametrize(
    ("title", "ok"),
    [
        ("ACME-45: login", True),
        ("acme-45 login", True),
        ("fix [ACME-45] login", True),
        ("ACME-450: other card", False),
        ("XACME-45: other card", False),
        ("login", False),
    ],
)
def test_key_in_title_matches_whole_tokens_only(title: str, ok: bool) -> None:
    assert key_in_title(title, "ACME-45") is ok


def test_a_merged_pr_is_not_taken_as_a_delivery_and_names_accept_delivery() -> None:
    issue = check(state="MERGED")

    assert issue is not None
    assert issue.code == "merged"
    assert "herdr-flow accept-delivery demo@acme-45-login" in issue.message


def test_a_closed_pr_is_refused_and_names_gh_pr_reopen() -> None:
    issue = check(state="CLOSED")

    assert issue is not None
    assert issue.code == "closed"
    assert f"gh pr reopen {URL}" in issue.message


def test_the_owner_can_accept_the_exact_pr_they_merged() -> None:
    assert check(state="MERGED", accepted_url=URL) is None
    assert check(state="MERGED", accepted_url="https://example.invalid/pr/99") is not None


def test_an_unreadable_title_is_retried_without_bothering_the_owner() -> None:
    issue = check(title=None)

    assert issue is not None
    assert (issue.code, issue.notify) == ("unreadable", False)


def test_the_branch_refusal_says_which_branch_to_arm() -> None:
    message = branch_key_message("demo", "feat/login", "ACME")

    assert "'feat/login'" in message
    assert "demo@acme-45-login" in message
    assert "herdr-orq plan --ticket ACME-45" in message


def test_a_known_delivery_issue_keeps_wait_until_pr_from_reaching() -> None:
    snapshot = FlowSnapshot(
        round=0,
        reviewed_round=-1,
        max_rounds=2,
        pending=0,
        pr_url=URL,
        awaiting_pr=False,
        processed_hash=None,
        verdicts=(),
    )

    assert evaluate(snapshot, WaitTarget.PR) is not None
    assert evaluate(replace(snapshot, delivery_issue="title"), WaitTarget.PR) is None

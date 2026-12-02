"""FlowKey parsing, slugs and agent-name resolution (pure domain, no mocks)."""

from __future__ import annotations

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from herdr_kit.flow.domain.errors import AgentNameTooLongError, FlowError
from herdr_kit.flow.domain.flow_key import (
    MAX_AGENT_NAME,
    FlowAgents,
    FlowKey,
    resolve_agents,
    slugify,
)

REPOS = st.from_regex(r"[a-z][a-z0-9_-]{0,15}", fullmatch=True)
# Branch and instance text as a human types it: anything but the separators, trimmed.
PARTS = st.text(
    alphabet=st.characters(blacklist_characters="@#", blacklist_categories=("Cs",)),
    max_size=20,
).map(str.strip)


def compose(repo: str, branch: str, instance: str) -> str:
    key = repo
    if branch:
        key += f"@{branch}"
    if instance:
        key += f"#{instance}"
    return key


@given(REPOS, PARTS, PARTS)
def test_parse_round_trips_every_part(repo: str, branch: str, instance: str) -> None:
    key = FlowKey.parse(compose(repo, branch, instance))

    assert key.raw == compose(repo, branch, instance)
    assert key.repo == repo
    assert key.branch_raw == branch
    assert key.branch == slugify(branch)
    assert key.instance == slugify(instance)


@given(REPOS, PARTS, PARTS)
def test_suffix_is_the_dash_joined_slugs_that_exist(repo: str, branch: str, instance: str) -> None:
    key = FlowKey.parse(compose(repo, branch, instance))

    expected = "".join(f"-{part}" for part in (slugify(branch), slugify(instance)) if part)
    assert key.suffix == expected


def test_parse_trims_repo_and_branch() -> None:
    key = FlowKey.parse(" demo @ Fix/One #2")

    parts = (key.repo, key.branch_raw, key.branch, key.instance)
    assert parts == ("demo", "Fix/One", "fix-one", "2")


def test_parse_keeps_slashes_in_the_raw_branch() -> None:
    key = FlowKey.parse("demo@feat/login")

    assert key.raw == "demo@feat/login"
    assert key.branch_raw == "feat/login"
    assert key.suffix == "-feat-login"


@given(st.text())
def test_slugify_is_idempotent_and_dash_separated(text: str) -> None:
    slug = slugify(text)

    assert re.fullmatch(r"([a-z0-9]+(-[a-z0-9]+)*)?", slug)
    assert slugify(slug) == slug


def test_plain_key_keeps_configured_names() -> None:
    agents = resolve_agents(FlowKey.parse("demo"), "demo-dev", {"qa": "demo-qa"})

    assert agents == FlowAgents("demo-dev", (("qa", "demo-qa"),))


def test_suffix_applies_to_worker_and_every_gate_in_order() -> None:
    agents = resolve_agents(
        FlowKey.parse("demo@feat/Login#2"), "demo-dev", {"review": "demo-rev", "qa": "demo-qa"}
    )

    assert agents.worker == "demo-dev-feat-login-2"
    assert agents.gates_by_role() == {
        "review": "demo-rev-feat-login-2",
        "qa": "demo-qa-feat-login-2",
    }
    assert list(agents.gates_by_role()) == ["review", "qa"]


def test_a_suffix_that_exactly_fills_the_limit_is_accepted() -> None:
    branch = "b" * (MAX_AGENT_NAME - len("demo-dev") - 1)

    agents = resolve_agents(FlowKey.parse(f"demo@{branch}"), "demo-dev", {})

    assert len(agents.worker) == MAX_AGENT_NAME


def test_one_char_over_the_limit_is_refused_naming_the_budget() -> None:
    branch = "b" * (MAX_AGENT_NAME - len("demo-dev"))

    with pytest.raises(AgentNameTooLongError, match="The suffix has 23 characters available"):
        resolve_agents(FlowKey.parse(f"demo@{branch}"), "demo-dev", {})


def test_the_longest_gate_sets_the_budget() -> None:
    with pytest.raises(AgentNameTooLongError) as excinfo:
        resolve_agents(FlowKey.parse("demo@" + "b" * 20), "dev", {"qa": "q" * 12})

    assert "(12 for 'dev' + 21 for '-" in str(excinfo.value)
    assert isinstance(excinfo.value, FlowError)


def test_a_suffixed_flow_without_gates_is_budgeted_on_the_worker() -> None:
    agents = resolve_agents(FlowKey.parse("demo#2"), "demo-dev", {})

    assert agents == FlowAgents("demo-dev-2", ())

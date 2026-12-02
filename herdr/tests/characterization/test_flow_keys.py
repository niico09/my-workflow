"""Flow keys `repo[@branch][#instance]`, config validation and agent naming (pure functions)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

if TYPE_CHECKING:
    from types import ModuleType


def config(**repo_overrides: Any) -> dict[str, Any]:
    repo = {"worker": "demo-dev", "gates": {"qa": "demo-qa", "review": "demo-rev"}}
    repo.update(repo_overrides)
    return {"defaults": {"max_rounds": 3, "timeout_ms": 5000}, "repos": {"demo": repo}}


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("demo", {"repo": "demo", "branch_raw": "", "branch": "", "instance": ""}),
        (
            "demo@fix/Landing Page",
            {
                "repo": "demo",
                "branch_raw": "fix/Landing Page",
                "branch": "fix-landing-page",
                "instance": "",
            },
        ),
        ("demo#2", {"repo": "demo", "branch_raw": "", "branch": "", "instance": "2"}),
        (
            "demo@feat/x#B",
            {"repo": "demo", "branch_raw": "feat/x", "branch": "feat-x", "instance": "b"},
        ),
        (" demo @ x ", {"repo": "demo", "branch_raw": "x", "branch": "x", "instance": ""}),
    ],
)
def test_parse_key(legacy: ModuleType, key: str, expected: dict[str, str]) -> None:
    assert legacy.parse_key(key) == expected


def test_split_key_returns_repo_branch_slug_and_instance(legacy: ModuleType) -> None:
    assert legacy.split_key("demo@Fix/One#2") == ("demo", "fix-one", "2")


@given(st.text())
def test_slugify_output_is_lowercase_dash_separated_and_idempotent(
    legacy: ModuleType, text: str
) -> None:
    slug = legacy.slugify(text)

    assert re.fullmatch(r"([a-z0-9]+(-[a-z0-9]+)*)?", slug)
    assert legacy.slugify(slug) == slug


def test_resolve_flow_plain_repo_keeps_configured_agent_names(legacy: ModuleType) -> None:
    flow = legacy.resolve_flow(config(path="/w/demo", workspace="Demo", layout="L"), "demo")

    assert flow == {
        "name": "demo",
        "base": "demo",
        "branch": "",
        "branch_raw": "",
        "instance": "",
        "suffix": "",
        "worker": "demo-dev",
        "gates": {"qa": "demo-qa", "review": "demo-rev"},
        "max_rounds": 3,
        "timeout_ms": 5000,
        "workspace": "Demo",
        "layout": "L",
        "path": "/w/demo",
    }


def test_resolve_flow_suffixes_every_agent_with_branch_and_instance(legacy: ModuleType) -> None:
    flow = legacy.resolve_flow(config(), "demo@feat/Login#2")

    assert flow["suffix"] == "-feat-login-2"
    assert flow["worker"] == "demo-dev-feat-login-2"
    assert flow["gates"] == {"qa": "demo-qa-feat-login-2", "review": "demo-rev-feat-login-2"}
    assert flow["branch_raw"] == "feat/Login"


def test_resolve_flow_accepts_a_suffix_that_exactly_fills_32_chars(legacy: ModuleType) -> None:
    # longest base name is 8 chars ("demo-dev"), so the suffix may add 24 chars incl. the dash.
    branch = "b" * 23
    flow = legacy.resolve_flow(config(), f"demo@{branch}")

    assert len(flow["worker"]) == legacy.MAX_AGENT_NAME == 32


def test_resolve_flow_refuses_agent_names_over_32_chars(legacy: ModuleType) -> None:
    with pytest.raises(legacy.FlowError) as excinfo:
        legacy.resolve_flow(config(), "demo@" + "b" * 24)

    assert str(excinfo.value) == (
        "flow key 'demo@" + "b" * 24 + "': agent names would exceed herdr's 32-char limit "
        "(8 for 'demo-dev' + 25 for '-" + "b" * 24 + "'). The suffix has 23 characters "
        "available. Use a shorter branch, or shorter agent names in flow.json."
    )


def test_resolve_flow_unknown_repo(legacy: ModuleType) -> None:
    with pytest.raises(legacy.FlowError, match=r"unknown repo 'nope' \(config has: demo\)"):
        legacy.resolve_flow(config(), "nope@x")


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"worker": " "}, "'worker' must be a non-empty agent name"),
        ({"max_rounds": 0}, "'max_rounds' must be an integer >= 1"),
        ({"max_rounds": True}, "'max_rounds' must be an integer >= 1"),
        ({"timeout_ms": 999}, "'timeout_ms' must be an integer >= 1000"),
        ({"gates": ["qa"]}, "'gates' must be an object"),
        ({"gates": {"Bad": "x"}}, "gate role must match"),
        ({"gates": {"qa": ""}}, "gate 'qa' needs a non-empty agent name"),
    ],
)
def test_resolve_flow_validates_repo_entry(
    legacy: ModuleType, overrides: dict[str, Any], message: str
) -> None:
    with pytest.raises(legacy.FlowError, match=re.escape(message)):
        legacy.resolve_flow(config(**overrides), "demo")


def test_repo_level_settings_override_defaults(legacy: ModuleType) -> None:
    flow = legacy.resolve_flow(config(max_rounds=7, timeout_ms=1000), "demo")

    assert (flow["max_rounds"], flow["timeout_ms"]) == (7, 1000)


def test_builtin_defaults_apply_without_a_defaults_block(legacy: ModuleType) -> None:
    flow = legacy.resolve_flow({"repos": {"demo": {"worker": "w"}}}, "demo")

    assert (flow["max_rounds"], flow["timeout_ms"], flow["gates"]) == (2, 900_000, {})


def test_validate_agent_names_rejects_shared_names(legacy: ModuleType) -> None:
    cfg = {"repos": {"a": {"worker": "dev"}, "b": {"worker": "x", "gates": {"qa": "dev"}}}}

    with pytest.raises(legacy.FlowError, match="'dev' is used by both 'a' and 'b'"):
        legacy.validate_agent_names(cfg)


def test_validate_agent_names_rejects_invalid_names(legacy: ModuleType) -> None:
    with pytest.raises(legacy.FlowError, match="is not a valid herdr agent name"):
        legacy.validate_agent_names({"repos": {"a": {"worker": "Dev"}}})


def test_flow_agents_for_repo_and_parent(legacy: ModuleType) -> None:
    cfg = config()
    cfg["parents"] = {"p": {"orchestrator": "p-orq"}}

    assert legacy.flow_agents(cfg, "demo#2") == ["demo-dev-2", "demo-qa-2", "demo-rev-2"]
    assert legacy.flow_agents(cfg, "p") == ["p-orq"]


def test_arm_target_requires_workspace_and_layout_for_plain_repo(legacy: ModuleType) -> None:
    with pytest.raises(legacy.FlowError, match="needs 'workspace' and 'layout' to arm"):
        legacy.arm_target(config(), "demo")


def test_arm_target_maps_slots_to_agents(legacy: ModuleType) -> None:
    target = legacy.arm_target(config(path="/w"), "demo@feat/x")

    assert target == {
        "name": "demo@feat/x",
        "workspace": None,
        "layout": None,
        "agents": {
            "developer": "demo-dev-feat-x",
            "qa": "demo-qa-feat-x",
            "review": "demo-rev-feat-x",
        },
        "base": "demo",
        "branch": "feat/x",
        "path": "/w",
    }


@pytest.mark.parametrize(
    ("key", "unit"),
    [("demo", "herdr-flow-watch-demo"), ("demo@feat/x#2", "herdr-flow-watch-demo-feat-x-2")],
)
def test_watcher_unit_name(legacy: ModuleType, key: str, unit: str) -> None:
    assert legacy.unit_name(key) == unit


@pytest.mark.parametrize(
    ("prefix", "branch", "instance", "expected"),
    [
        ("", "acme-45-login", "", None),
        ("acme", "acme-45-login", "", "ACME-45"),
        ("ACME", "feat/ACME-7-x", "", "ACME-7"),
        ("acme", "other-9-thing", "", None),
        ("acme", "feat/answer", "12", "ACME-12"),
    ],
)
def test_commit_key(
    legacy: ModuleType, prefix: str, branch: str, instance: str, expected: str | None
) -> None:
    cfg = {"repos": {"demo": {"worker": "w", "commit_key_prefix": prefix}}}
    repo = {"base": "demo", "instance": instance}

    assert legacy.commit_key(cfg, repo, branch) == expected


def test_stack_threshold_default_override_and_validation(legacy: ModuleType) -> None:
    repo = {"base": "demo"}

    assert legacy.stack_threshold({"repos": {"demo": {}}}, repo) == 400
    assert (
        legacy.stack_threshold(
            {"defaults": {"stack_threshold_lines": 50}, "repos": {"demo": {}}}, repo
        )
        == 50
    )
    assert legacy.stack_threshold({"repos": {"demo": {"stack_threshold_lines": 0}}}, repo) == 0
    with pytest.raises(legacy.FlowError, match="'stack_threshold_lines' must be an integer >= 0"):
        legacy.stack_threshold({"repos": {"demo": {"stack_threshold_lines": -1}}}, repo)

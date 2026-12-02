"""FlowConfig: top-level validation at load, per-repo validation on access."""

from __future__ import annotations

from typing import Any

import pytest

from herdr_kit.flow.domain.config import (
    DEFAULT_MAX_ROUNDS,
    DEFAULT_TIMEOUT_MS,
    FlowConfig,
    RepoSettings,
)
from herdr_kit.flow.domain.errors import ConfigError, UnknownRepoError


def document(**repo: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"worker": "demo-dev", "gates": {"qa": "demo-qa"}}
    entry.update(repo)
    return {"defaults": {"max_rounds": 3}, "repos": {"demo": entry}}


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ([], "cfg: expected a JSON object"),
        ({}, "cfg: expected a non-empty 'repos' object"),
        ({"repos": {}}, "cfg: expected a non-empty 'repos' object"),
        ({"repos": []}, "cfg: expected a non-empty 'repos' object"),
    ],
)
def test_from_document_rejects_a_bad_top_level(raw: object, message: str) -> None:
    with pytest.raises(ConfigError, match=f"^{message}$"):
        FlowConfig.from_document(raw, "cfg")


def test_from_document_rejects_an_invalid_agent_name() -> None:
    with pytest.raises(ConfigError, match="gate 'qa' agent 'Bad Name' is not a valid herdr"):
        FlowConfig.from_document(document(gates={"qa": "Bad Name"}), "cfg")


def test_from_document_rejects_an_agent_shared_by_two_repos() -> None:
    raw = {"repos": {"a": {"worker": "dev"}, "b": {"worker": "x", "gates": {"qa": "dev"}}}}

    with pytest.raises(ConfigError, match="agent name 'dev' is used by both 'a' and 'b'"):
        FlowConfig.from_document(raw, "cfg")


def test_a_broken_repo_entry_does_not_fail_the_load() -> None:
    config = FlowConfig.from_document(document(max_rounds=0), "cfg")

    with pytest.raises(ConfigError, match="'max_rounds' must be an integer >= 1"):
        config.repo_settings("demo")


def test_repo_settings_fall_back_to_defaults_then_builtins() -> None:
    config = FlowConfig.from_document(document(worker=" demo-dev "), "cfg")

    assert config.repo_settings("demo") == RepoSettings("demo", "demo-dev", 3, DEFAULT_TIMEOUT_MS)
    bare = FlowConfig.from_document({"repos": {"demo": {"worker": "w"}}}, "cfg")
    assert bare.repo_settings("demo").max_rounds == DEFAULT_MAX_ROUNDS


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"worker": ""}, "'worker' must be a non-empty agent name"),
        ({"max_rounds": True}, "'max_rounds' must be an integer >= 1"),
        ({"timeout_ms": 999}, "'timeout_ms' must be an integer >= 1000"),
    ],
)
def test_repo_settings_validate_the_entry(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        FlowConfig(document(**overrides)).repo_settings("demo")


def test_unknown_repo_lists_the_configured_ones() -> None:
    with pytest.raises(UnknownRepoError, match=r"unknown repo 'nope' \(config has: demo\)"):
        FlowConfig(document()).repo_settings("nope")


def test_repo_gates_are_trimmed_and_optional() -> None:
    assert FlowConfig(document(gates={"qa": " demo-qa "})).repo_gates("demo") == {"qa": "demo-qa"}
    assert FlowConfig(document(gates=None)).repo_gates("demo") == {}


@pytest.mark.parametrize(
    ("gates", "message"),
    [
        (["qa"], "'gates' must be an object of role->agent name"),
        ({"QA": "x"}, "gate role must match"),
        ({"qa": " "}, "gate 'qa' needs a non-empty agent name"),
    ],
)
def test_repo_gates_validate_roles_and_agents(gates: object, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        FlowConfig(document(gates=gates)).repo_gates("demo")


def test_max_parallel_defaults_to_three() -> None:
    assert FlowConfig.from_document(document(), "cfg").max_parallel == 3


def test_max_parallel_comes_from_the_defaults() -> None:
    raw = document()
    raw["defaults"]["max_parallel"] = 5

    assert FlowConfig.from_document(raw, "cfg").max_parallel == 5


@pytest.mark.parametrize("value", [0, -1, "2", True])
def test_an_invalid_max_parallel_is_a_config_error(value: object) -> None:
    raw = document()
    raw["defaults"]["max_parallel"] = value

    with pytest.raises(ConfigError, match="max_parallel"):
        _ = FlowConfig.from_document(raw, "cfg").max_parallel


def test_the_base_branch_is_optional() -> None:
    config = FlowConfig.from_document(document(base_branch=" develop "), "cfg")

    assert config.repo_base_branch("demo") == "develop"
    assert FlowConfig.from_document(document(), "cfg").repo_base_branch("demo") is None

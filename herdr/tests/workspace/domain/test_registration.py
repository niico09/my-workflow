"""Merging a parent and its repos into a flow.json document: add, never overwrite."""

from __future__ import annotations

import copy

import pytest
from hypothesis import given
from hypothesis import strategies as st

from herdr_kit.workspace.domain.classification import RepoKind
from herdr_kit.workspace.domain.registration import (
    Registration,
    RegistrationError,
    RepoRegistration,
    merge_registration,
    side_of,
)

REG = Registration(
    parent_key="acme",
    parent_path="/work/Acme",
    repos=(
        RepoRegistration("acme-be", "/work/Acme/Acme-be", "back"),
        RepoRegistration("acme-fe", "/work/Acme/Acme-fe", "front"),
    ),
)


def test_an_empty_config_gets_the_parent_and_every_repo_with_defaults() -> None:
    result = merge_registration(None, REG)

    assert result.document["repos"]["acme-be"] == {
        "worker": "acme-be-1",
        "gates": {"qa": "acme-be-qa", "review": "acme-be-review"},
        "path": "/work/Acme/Acme-be",
        "parent": "acme",
        "side": "back",
    }
    assert result.document["parents"]["acme"] == {
        "path": "/work/Acme",
        "repos": ["acme-be", "acme-fe"],
        "back": "acme-be",
        "front": "acme-fe",
    }
    assert result.changes == (
        "+ repos.acme-be",
        "+ repos.acme-fe",
        "+ parents.acme",
    )


def test_existing_values_are_kept_and_only_missing_fields_are_added() -> None:
    existing = {
        "defaults": {"max_rounds": 3},
        "repos": {
            "acme-be": {"worker": "be-dev", "path": "/work/Acme/Acme-be", "side": "api"},
        },
        "parents": {"acme": {"path": "/elsewhere", "orchestrator": "acme-orq"}},
    }

    result = merge_registration(existing, REG)

    be = result.document["repos"]["acme-be"]
    assert be == {"worker": "be-dev", "path": "/work/Acme/Acme-be", "side": "api", "parent": "acme"}
    assert result.document["parents"]["acme"]["path"] == "/elsewhere"
    assert result.document["parents"]["acme"]["orchestrator"] == "acme-orq"
    assert result.document["defaults"] == {"max_rounds": 3}
    assert "+ repos.acme-be.parent" in result.changes
    assert "+ parents.acme.repos" in result.changes


def test_a_repo_registered_under_another_key_is_matched_by_path() -> None:
    existing = {"repos": {"backend": {"worker": "b-1", "path": "/work/Acme/Acme-be/"}}}

    result = merge_registration(existing, REG)

    assert "acme-be" not in result.document["repos"]
    assert result.document["repos"]["backend"]["side"] == "back"
    assert result.document["parents"]["acme"]["back"] == "backend"


def test_a_key_taken_by_another_path_is_skipped() -> None:
    existing = {"repos": {"acme-be": {"worker": "x-1", "path": "/other/Acme-be"}}}

    result = merge_registration(existing, REG)

    assert result.document["repos"]["acme-be"] == {"worker": "x-1", "path": "/other/Acme-be"}
    assert result.skipped == ("acme-be: key already used for /other/Acme-be",)


def test_a_new_repo_whose_agent_names_are_taken_is_skipped() -> None:
    existing = {"repos": {"legacy": {"worker": "acme-fe-1", "path": "/x"}}}

    result = merge_registration(existing, REG)

    assert "acme-fe" not in result.document["repos"]
    assert result.skipped == ("acme-fe: agent name acme-fe-1 is already used",)


def test_a_key_too_long_for_agent_names_is_skipped() -> None:
    long_key = "a" * 26
    reg = Registration("p", "/p", (RepoRegistration(long_key, "/p/x", "back"),))

    result = merge_registration(None, reg)

    assert result.skipped == (f"{long_key}: agent name {long_key}-review exceeds 32 characters",)


def test_repos_left_out_before_the_merge_are_reported_first() -> None:
    reg = Registration(
        "acme",
        "/work/Acme",
        (RepoRegistration("acme-be", "/work/Acme/Acme-be", "back"),),
        skipped=("qa-lab: qa is not a development repo",),
    )
    existing = {"repos": {"acme-be": {"worker": "x-1", "path": "/other/Acme-be"}}}

    result = merge_registration(existing, reg)

    assert "qa-lab" not in result.document["repos"]
    assert result.document["parents"]["acme"]["repos"] == []
    assert result.skipped == (
        "qa-lab: qa is not a development repo",
        "acme-be: key already used for /other/Acme-be",
    )


@pytest.mark.parametrize("document", [[], {"repos": []}, {"repos": {}, "parents": "x"}])
def test_a_config_of_the_wrong_shape_is_refused(document: object) -> None:
    with pytest.raises(RegistrationError):
        merge_registration(document, REG)


def test_the_input_document_is_not_mutated() -> None:
    existing = {"repos": {"acme-be": {"worker": "be-dev", "path": "/work/Acme/Acme-be"}}}
    snapshot = copy.deepcopy(existing)

    merge_registration(existing, REG)

    assert existing == snapshot


@pytest.mark.parametrize(
    ("kinds", "side"),
    [
        ((RepoKind.BACKEND,), "back"),
        ((RepoKind.FRONTEND, RepoKind.E2E), "front"),
        ((RepoKind.BACKEND, RepoKind.E2E), "back"),
        ((RepoKind.E2E,), None),
        ((RepoKind.QA,), None),
        ((RepoKind.BACKEND, RepoKind.QA), None),
        ((RepoKind.LIBRARY,), None),
        ((RepoKind.INFRA,), None),
        ((RepoKind.UNKNOWN,), None),
    ],
)
def test_only_development_repos_have_a_side(kinds: tuple[RepoKind, ...], side: str | None) -> None:
    assert side_of(kinds) == side


SCALARS = st.one_of(st.text(max_size=5), st.integers(), st.booleans(), st.none())
ENTRY = st.dictionaries(st.sampled_from(["worker", "path", "side", "parent", "x"]), SCALARS)


@given(st.dictionaries(st.sampled_from(["acme-be", "acme-fe", "other"]), ENTRY))
def test_merging_never_changes_or_removes_an_existing_value(
    repos: dict[str, dict[str, object]],
) -> None:
    existing: dict[str, object] = {"repos": repos}

    try:
        merged = merge_registration(existing, REG).document
    except RegistrationError:
        return
    for key, entry in repos.items():
        for field, value in entry.items():
            assert merged["repos"][key][field] == value

"""``parents.<p>.verification.copy_files``: the env files a verification may copy."""

from __future__ import annotations

from typing import Any

import pytest

from herdr_kit.flow.domain.config import FlowConfig
from herdr_kit.flow.domain.copy_files import EnvCopy
from herdr_kit.flow.domain.errors import ConfigError

PARENT = "/w/Acme"


def config(copy_files: object = None, *, verification: object = None) -> FlowConfig:
    parent: dict[str, Any] = {"path": PARENT, "repos": ["acme-be", "acme-fe", "qa-lab"]}
    if verification is not None:
        parent["verification"] = verification
    elif copy_files is not None:
        parent["verification"] = {"copy_files": copy_files}
    document: dict[str, Any] = {
        "repos": {
            "acme-be": {"path": f"{PARENT}/Acme-be", "worker": "be-1", "side": "back"},
            "acme-fe": {"path": f"{PARENT}/Acme-fe", "worker": "fe-1", "side": "front"},
            "qa-lab": {"path": f"{PARENT}/qa-lab", "worker": "qa-1"},
            "other": {"path": "/w/Other/api", "worker": "ot-1", "side": "back"},
        },
        "parents": {"acme": parent},
    }
    return FlowConfig.from_document(document, "flow.json")


def test_allowlisted_files_map_to_their_dev_repo() -> None:
    copies = config(["Acme-be/db/.env", "Acme-fe/.env"]).verification_copy_files("acme")

    assert copies == (
        EnvCopy("acme-be", "Acme-be/db/.env", "db/.env"),
        EnvCopy("acme-fe", "Acme-fe/.env", ".env"),
    )


@pytest.mark.parametrize("verification", [None, {}, {"copy_files": []}])
def test_without_an_allowlist_nothing_is_copied(verification: object) -> None:
    assert config(verification=verification).verification_copy_files("acme") == ()


def test_an_unknown_parent_copies_nothing() -> None:
    assert config(["Acme-fe/.env"]).verification_copy_files("nope") == ()


def test_the_parent_is_found_by_its_path() -> None:
    cfg = config()

    assert cfg.parent_key_at(PARENT) == "acme"
    assert cfg.parent_key_at(f"{PARENT}/") == "acme"
    assert cfg.parent_key_at("/w/Elsewhere") is None


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("Acme-fe/.env", "must be a list of paths"),
        ([3], "must be a list of paths"),
        ([""], "is not a relative path"),
        (["/w/Acme/Acme-fe/.env"], "is not a relative path"),
        (["Acme-fe/../Acme-be/.env"], "must not contain '..'"),
        (["Acme-fe/.env.prod"], "looks like a production file"),
        (["Acme-fe/PROD/.env"], "looks like a production file"),
        (["Acme-be/.env.Production"], "looks like a production file"),
        (["Acme-fe/.env", "Acme-fe/./.env"], "listed twice"),
        (["qa-lab/.env"], "is not inside a backend or frontend repo of parent 'acme'"),
        (["Acme-fe"], "is not inside a backend or frontend repo of parent 'acme'"),
        (["Other/.env"], "is not inside a backend or frontend repo of parent 'acme'"),
    ],
)
def test_unsafe_entries_are_refused(raw: object, message: str) -> None:
    with pytest.raises(ConfigError, match=message) as caught:
        config(raw).verification_copy_files("acme")

    assert str(caught.value).startswith("parents.acme.verification.copy_files")


def test_verification_must_be_an_object() -> None:
    with pytest.raises(ConfigError, match=r"parents\.acme\.verification: must be an object"):
        config(verification=["Acme-fe/.env"]).verification_copy_files("acme")


def test_existing_configs_without_verification_still_load() -> None:
    cfg = config()

    assert cfg.repo_names() == ["acme-be", "acme-fe", "other", "qa-lab"]

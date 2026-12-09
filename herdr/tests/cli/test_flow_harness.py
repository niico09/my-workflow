"""herdr-flow renders its prompts from $HERDR_HARNESS when it names a harness."""

from __future__ import annotations

import shutil
from importlib.resources import as_file, files
from typing import TYPE_CHECKING

import pytest

from herdr_kit.cli import _legacy_flow as flow
from herdr_kit.flow.domain.errors import FlowError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture(autouse=True)
def fresh_harness() -> Iterator[None]:
    flow._harness.cache_clear()  # pyright: ignore[reportPrivateUsage]
    yield
    flow._harness.cache_clear()  # pyright: ignore[reportPrivateUsage]


def test_the_contract_comes_from_the_harness_named_by_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with as_file(files("herdr_kit.harness").joinpath("builtin")) as builtin:
        shutil.copytree(builtin, tmp_path / "h")
    (tmp_path / "h" / "flow" / "developer_contract.md").write_text(
        "Custom contract for $flow_key.\n", encoding="utf-8"
    )
    monkeypatch.setenv("HERDR_HARNESS", str(tmp_path / "h"))

    assert flow.developer_contract("demo@feat-x") == "Custom contract for demo@feat-x."


def test_an_invalid_harness_in_the_environment_is_a_flow_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HERDR_HARNESS", str(tmp_path / "nope"))

    with pytest.raises(FlowError, match=r"HERDR_HARNESS: .*harness\.toml"):
        flow.developer_contract("demo@feat-x")


def test_a_harness_missing_flow_templates_is_a_flow_error_naming_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "h").mkdir()
    (tmp_path / "h" / "contract.md").write_text("Contract $flow_key\n", encoding="utf-8")
    (tmp_path / "h" / "harness.toml").write_text(
        'name = "partial"\nversion = "1"\n'
        '[templates."flow.developer_contract"]\nfile = "contract.md"\n'
        'placeholders = ["flow_key"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("HERDR_HARNESS", str(tmp_path / "h"))

    with pytest.raises(FlowError, match=r"HERDR_HARNESS: .*missing templates: .*flow\.gate_brief"):
        flow.developer_contract("demo@feat-x")

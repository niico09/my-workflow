"""A harness directory on disk: harness.toml plus template files, and the bundled one."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.fs_harness import (
    HARNESS_ENV,
    load_builtin_harness,
    load_harness,
    load_selected_harness,
)
from herdr_kit.harness.domain.harness import HarnessError

if TYPE_CHECKING:
    from pathlib import Path


def write_harness(root: Path, body: str = "Task: $task\n") -> Path:
    (root / "prompts").mkdir(parents=True)
    (root / "prompts" / "plan.md").write_text(body, encoding="utf-8")
    (root / "harness.toml").write_text(
        'name = "mine"\nversion = "2"\n\n'
        '[templates.plan]\nfile = "prompts/plan.md"\nplaceholders = ["task"]\n',
        encoding="utf-8",
    )
    return root


def test_load_harness_renders_from_disk(tmp_path: Path) -> None:
    harness = load_harness(write_harness(tmp_path))

    assert harness.render("plan", task="x") == "Task: x"
    assert str(harness.id).startswith("mine@2+")


def test_editing_a_template_changes_the_id(tmp_path: Path) -> None:
    before = load_harness(write_harness(tmp_path / "a")).id
    after = load_harness(write_harness(tmp_path / "b", "Task: $task!\n")).id

    assert before.version == after.version
    assert before != after


def test_missing_directory_or_manifest_is_a_harness_error(tmp_path: Path) -> None:
    with pytest.raises(HarnessError, match=r"harness\.toml"):
        load_harness(tmp_path)


def test_invalid_toml_is_a_harness_error(tmp_path: Path) -> None:
    (tmp_path / "harness.toml").write_text("name = ", encoding="utf-8")

    with pytest.raises(HarnessError, match="invalid TOML"):
        load_harness(tmp_path)


def test_a_template_file_outside_the_harness_is_refused(tmp_path: Path) -> None:
    (tmp_path / "harness.toml").write_text(
        'name = "mine"\nversion = "2"\n[templates.plan]\nfile = "../x.md"\nplaceholders = []\n',
        encoding="utf-8",
    )

    with pytest.raises(HarnessError, match=r"outside the harness"):
        load_harness(tmp_path)


def test_the_bundled_harness_ships_with_the_package() -> None:
    harness = load_builtin_harness()

    assert harness.id.name == "herdr"


def test_selection_prefers_the_option_then_the_environment_then_the_bundle(
    tmp_path: Path,
) -> None:
    option = write_harness(tmp_path / "option")
    env = {HARNESS_ENV: str(write_harness(tmp_path / "env", "Env: $task\n"))}

    assert load_selected_harness(str(option), env).render("plan", task="x") == "Task: x"
    assert load_selected_harness(None, env).render("plan", task="x") == "Env: x"
    assert load_selected_harness(None, {}).id.name == "herdr"
    assert load_selected_harness("", {HARNESS_ENV: ""}).id.name == "herdr"

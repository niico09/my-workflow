"""A harness directory on disk: harness.toml plus template files, and the bundled one."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.fs_harness import (
    HARNESS_ENV,
    HarnessExistsError,
    load_builtin_harness,
    load_harness,
    load_selected_harness,
    selected_harness_dir,
    write_harness_variant,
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


def test_the_bundled_harness_ships_an_invariants_template() -> None:
    harness = load_builtin_harness()

    template = harness.template("flow.invariants")
    assert template.placeholders == frozenset()
    rendered = harness.render("flow.invariants")
    assert "@given" in rendered
    assert "illegal transition" in rendered


def test_selection_prefers_the_option_then_the_environment_then_the_bundle(
    tmp_path: Path,
) -> None:
    option = write_harness(tmp_path / "option")
    env = {HARNESS_ENV: str(write_harness(tmp_path / "env", "Env: $task\n"))}

    assert load_selected_harness(str(option), env).render("plan", task="x") == "Task: x"
    assert load_selected_harness(None, env).render("plan", task="x") == "Env: x"
    assert load_selected_harness(None, {}).id.name == "herdr"
    assert load_selected_harness("", {HARNESS_ENV: ""}).id.name == "herdr"


def write_two_templates(root: Path) -> Path:
    write_harness(root)
    (root / "prompts" / "fix.md").write_text("Fix $findings\n", encoding="utf-8")
    (root / "notes.txt").write_text("not a template\n", encoding="utf-8")
    manifest = root / "harness.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8")
        + '\n[templates.fix]\nfile = "prompts/fix.md"\nplaceholders = ["findings"]\n',
        encoding="utf-8",
    )
    return root


def siblings(path: Path) -> list[str]:
    return sorted(p.name for p in path.parent.iterdir())


def test_selected_harness_dir_follows_the_same_selection(tmp_path: Path) -> None:
    option = write_harness(tmp_path / "option")
    env = {HARNESS_ENV: str(write_harness(tmp_path / "env"))}

    with selected_harness_dir(str(option), env) as root:
        assert root == option.resolve()
    with selected_harness_dir(None, env) as root:
        assert root == (tmp_path / "env").resolve()
    with selected_harness_dir("", {}) as root:
        assert load_harness(root).id == load_builtin_harness().id


def test_a_variant_copies_the_source_replaces_templates_and_bumps_the_version(
    tmp_path: Path,
) -> None:
    source = write_two_templates(tmp_path / "source")
    out = tmp_path / "candidates" / "next"

    written = write_harness_variant(source, out, version="3", texts={"plan": "Plan: $task"})

    loaded = load_harness(out)
    assert written.id == loaded.id
    assert (loaded.id.name, loaded.id.version) == ("mine", "3")
    assert loaded.render("plan", task="x") == "Plan: x"
    assert (out / "prompts" / "plan.md").read_text(encoding="utf-8") == "Plan: $task\n"
    for unchanged in ("prompts/fix.md", "notes.txt"):
        assert (out / unchanged).read_bytes() == (source / unchanged).read_bytes()
    assert 'version = "3"' in (out / "harness.toml").read_text(encoding="utf-8")
    assert load_harness(source).id.version == "2"
    assert siblings(out) == ["next"]


def test_an_existing_out_is_refused_and_left_untouched(tmp_path: Path) -> None:
    source = write_harness(tmp_path / "source")
    out = tmp_path / "out"
    out.mkdir()

    with pytest.raises(HarnessExistsError, match="already exists"):
        write_harness_variant(source, out, version="3", texts={"plan": "Plan: $task"})

    assert list(out.iterdir()) == []


def test_an_out_inside_the_source_is_refused(tmp_path: Path) -> None:
    source = write_harness(tmp_path / "source")

    with pytest.raises(HarnessError, match="inside"):
        write_harness_variant(source, source / "next", version="3", texts={"plan": "P $task"})

    assert not (source / "next").exists()


@pytest.mark.parametrize(
    ("texts", "message"),
    [({"missing": "x"}, "no template: missing"), ({"plan": "Plan: $other"}, "undeclared")],
)
def test_a_variant_that_does_not_load_writes_nothing(
    tmp_path: Path, texts: dict[str, str], message: str
) -> None:
    source = write_harness(tmp_path / "source")
    out = tmp_path / "out" / "next"

    with pytest.raises(HarnessError, match=message):
        write_harness_variant(source, out, version="3", texts=texts)

    assert not out.exists()
    assert not out.parent.exists() or list(out.parent.iterdir()) == []

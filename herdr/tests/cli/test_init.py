"""``herdr-init`` end to end on a synthetic parent, without any LLM."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.cli.init import main

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def make_parent(tmp_path: Path) -> Path:
    parent = tmp_path / "Acme"
    be = parent / "Acme-be"
    (be / ".git").mkdir(parents=True)
    (be / "functions").mkdir()
    (be / "firebase.json").write_text("{}", encoding="utf-8")
    (be / "package.json").write_text(
        json.dumps({"dependencies": {"firebase-functions": "1"}, "scripts": {"dev": "x"}}),
        encoding="utf-8",
    )
    qa = parent / "qa-lab"
    for path in (
        "scripts/client-up.sh",
        "manifests/acme.json",
        "agents/qa-tester.md",
        "templates/findings.md",
    ):
        (qa / path).parent.mkdir(parents=True, exist_ok=True)
        (qa / path).write_text("#\n", encoding="utf-8")
    (qa / ".git").mkdir()
    (parent / "AuthKey_TEST.p8").write_text("SECRET-CONTENT-XYZ", encoding="utf-8")
    (parent / "roadmap.md").write_text("# Roadmap\n", encoding="utf-8")
    web = parent / "web" / "propiedades"
    web.mkdir(parents=True)
    for n in range(30):
        (web / f"casa-{n}.html").write_text("<html></html>", encoding="utf-8")
    (parent / "web" / "build.mjs").write_text("//", encoding="utf-8")
    return parent


def test_dry_run_prints_the_plan_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = make_parent(tmp_path)

    code = main([str(parent), "--dry-run", "--no-llm"])

    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "repo Acme-be: backend (high) [new]" in out
    assert "repo qa-lab: qa (high) [new]" in out
    assert "doc  AuthKey_TEST.p8: secret [new]" in out
    assert "dir  web/: 31 files [new] (summary)" in out
    assert "web/propiedades" not in out
    assert not (parent / ".herdr").exists()


def test_no_llm_writes_the_manifest_and_a_rerun_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = make_parent(tmp_path)

    assert main([str(parent), "--no-llm"]) == EXIT_OK
    manifest_path = parent / ".herdr" / "manifest.json"
    first = manifest_path.read_text(encoding="utf-8")
    assert main([str(parent), "--no-llm"]) == EXIT_OK

    assert manifest_path.read_text(encoding="utf-8") == first
    assert "manifest unchanged" in capsys.readouterr().out
    assert "SECRET-CONTENT-XYZ" not in first
    assert (parent / ".herdr" / "context" / "Acme-be.md").is_file()
    qa = next(r for r in json.loads(first)["repos"] if r["name"] == "qa-lab")
    assert qa["kinds"] == ["qa"]
    assert qa["qa"] == {"manifests": ["manifests/acme.json"], "up_script": "scripts/client-up.sh"}


def test_a_missing_parent_is_a_usage_error(tmp_path: Path) -> None:
    assert main([str(tmp_path / "nope"), "--no-llm"]) == EXIT_USAGE


def test_register_adds_missing_entries_keeps_existing_ones_and_backs_up(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = make_parent(tmp_path)
    config = tmp_path / "flow.json"
    existing = {"repos": {"acme-be": {"worker": "be-dev", "path": str(parent / "Acme-be")}}}
    config.write_text(json.dumps(existing), encoding="utf-8")

    code = main([str(parent), "--no-llm", "--register", "--config", str(config)])

    merged = json.loads(config.read_text(encoding="utf-8"))
    assert code == EXIT_OK
    assert merged["repos"]["acme-be"]["worker"] == "be-dev"
    assert merged["repos"]["acme-be"]["side"] == "back"
    assert merged["parents"]["acme"]["back"] == "acme-be"
    assert merged["parents"]["acme"]["repos"] == ["acme-be"]
    assert "qa-lab" not in merged["repos"]
    backups = list(tmp_path.glob("flow.json.bak-*"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8")) == existing
    out = capsys.readouterr().out
    assert "+ repos.acme-be.side" in out
    assert "skipped qa-lab: qa is not a development repo" in out


def test_register_in_a_dry_run_writes_no_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = make_parent(tmp_path)
    config = tmp_path / "flow.json"

    code = main([str(parent), "--dry-run", "--register", "--config", str(config)])

    assert code == EXIT_OK
    assert not config.exists()
    assert "register: would update" in capsys.readouterr().out


def test_register_refuses_a_config_that_is_not_json(tmp_path: Path) -> None:
    parent = make_parent(tmp_path)
    config = tmp_path / "flow.json"
    config.write_text("{oops", encoding="utf-8")

    assert main([str(parent), "--no-llm", "--register", "--config", str(config)]) == EXIT_USAGE
    assert config.read_text(encoding="utf-8") == "{oops"


def test_outputs_are_excluded_locally_when_the_parent_is_a_git_repo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    parent = make_parent(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=parent, check=True)
    exclude = parent / ".git" / "info" / "exclude"

    assert main([str(parent), "--dry-run", "--no-llm"]) == EXIT_OK
    assert ".herdr/" not in exclude.read_text(encoding="utf-8")
    assert main([str(parent), "--no-llm"]) == EXIT_OK
    assert main([str(parent), "--no-llm"]) == EXIT_OK

    lines = exclude.read_text(encoding="utf-8").splitlines()
    assert lines.count(".herdr/") == 1
    assert not (parent / ".gitignore").exists()
    out = capsys.readouterr().out
    assert f"git: added .herdr/ to {exclude}" in out
    assert f"git: .herdr/ already excluded in {exclude}" in out


def test_an_unreadable_harness_is_a_usage_error_before_anything_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = make_parent(tmp_path)

    assert main([str(parent), "--harness", str(tmp_path / "nope")]) == EXIT_USAGE

    assert "harness.toml" in capsys.readouterr().err
    assert not (parent / ".herdr").exists()


def test_a_selected_harness_is_checked_even_without_an_llm(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = make_parent(tmp_path)

    code = main([str(parent), "--no-llm", "--dry-run", "--harness", str(tmp_path / "nope")])

    assert code == EXIT_USAGE
    assert "harness.toml" in capsys.readouterr().err


def test_a_harness_without_the_init_templates_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = make_parent(tmp_path)
    empty = tmp_path / "empty-harness"
    empty.mkdir()
    (empty / "harness.toml").write_text('name = "e"\nversion = "1"\n[templates]\n', "utf-8")

    assert main([str(parent), "--harness", str(empty)]) == EXIT_USAGE

    assert "missing templates: workspace." in capsys.readouterr().err
    assert not (parent / ".herdr").exists()

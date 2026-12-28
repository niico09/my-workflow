"""``herdr-orq drain-patterns``: read archived flow findings and mine repeated patterns."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from herdr_kit.cli.exit_codes import EXIT_OK
from herdr_kit.cli.orq import main

if TYPE_CHECKING:
    from pathlib import Path


def write_finding(
    root: Path,
    flow: str,
    round_name: str | None,
    filename: str,
    body: str,
) -> Path:
    archive = root / flow / "archive"
    path = archive / filename if round_name is None else archive / round_name / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"<!-- herdr-flow role=review diff=abcdef1234567890 -->\n{body}\n")
    return path


def test_it_reads_round_dirs_only_through_archive_and_groups_by_category(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "flow"
    write_finding(
        state,
        "flow-a@one",
        "round-1",
        "review-1.md",
        "major: redundant comment restates the code",
    )
    write_finding(
        state,
        "flow-a@two",
        "round-2",
        "qa-1.md",
        "minor: obvious comment adds no value",
    )
    write_finding(
        state,
        "flow-a@one",
        "round-1",
        "review-2.md",
        "major: Missing type annotation on helper",
    )
    write_finding(state, "flow-a@two", "round-1", "review-3.md", "major: Missing type annotation")
    write_finding(
        state,
        "flow-a@one",
        "round-1",
        "ignored.txt",
        "not a markdown finding",
    )

    code = main(["drain-patterns", "--flow-state-dir", str(state)])

    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "4 finding(s) in all flows, 2 pattern(s) at min 2" in out
    assert "2x  [redundant-comment] redundant-comment" in out
    assert "2x  [typing] typing" in out
    assert "promote lint:" in out
    assert "promote types: pyright strict" in out
    assert out.index("redundant-comment") < out.index("[typing]")


def test_direct_archive_files_are_read_and_flow_filter_limits_the_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "flow"
    write_finding(state, "flow-a@one", None, "old.md", "minor: commented-out code: # return x")
    write_finding(state, "flow-a@two", "round-1", "new.md", "major: commented-out code: # return y")
    write_finding(
        state, "flow-a@two", "round-1", "single.md", "major: Use pathlib instead of os.path"
    )

    assert (
        main(["drain-patterns", "--flow-state-dir", str(state), "--flow", "flow-a@one"]) == EXIT_OK
    )
    out = capsys.readouterr().out
    assert "in flow flow-a@one" in out
    assert "no repeated pattern at min 2" in out

    assert (
        main(
            [
                "drain-patterns",
                "--flow-state-dir",
                str(state),
                "--flow",
                "flow-a@one",
                "--min",
                "1",
                "--json",
            ]
        )
        == EXIT_OK
    )
    document = json.loads(capsys.readouterr().out)
    assert document["total_findings"] == 1
    assert document["min_count"] == 1
    assert document["patterns"][0]["category"] == "commented-out-code"
    assert document["patterns"][0]["flows"] == ["flow-a@one"]

    assert main(["drain-patterns", "--flow-state-dir", str(state), "--flow", "nope"]) == EXIT_OK
    assert "no archived findings" in capsys.readouterr().out


def test_json_prints_the_report_and_masks_secrets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "flow"
    token = "sk-" + "a" * 24
    gh_token = "ghp_" + "b" * 30
    write_finding(
        state, "flow-a@one", "round-1", "a.md", f"major: Missing test for API_KEY={token}"
    )
    write_finding(state, "flow-a@two", "round-1", "b.md", f"minor: Missing test for {gh_token}")

    assert main(["drain-patterns", "--flow-state-dir", str(state), "--json"]) == EXIT_OK

    raw = capsys.readouterr().out
    assert token not in raw
    assert gh_token not in raw
    assert "***" in raw
    document = json.loads(raw)
    assert document["total_findings"] == 2
    assert document["min_count"] == 2
    [pattern] = document["patterns"]
    assert pattern["category"] == "missing-tests"
    assert pattern["count"] == 2
    assert pattern["flows"] == ["flow-a@one", "flow-a@two"]
    assert pattern["severities"] == ["major", "minor"]
    assert pattern["suggestion"]["kind"] == "regression-test"
    assert "Missing test" in pattern["sample"]


def test_missing_state_dir_is_empty_and_success(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["drain-patterns", "--flow-state-dir", str(tmp_path / "missing")]) == EXIT_OK
    assert "no archived findings" in capsys.readouterr().out


def test_min_must_be_at_least_one(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["drain-patterns", "--flow-state-dir", str(tmp_path), "--min", "0"])

    assert excinfo.value.code != 0


def test_findings_archived_by_reset_and_late_issues_are_mined(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "flow"
    write_finding(
        state,
        "flow-a@one",
        "reset-20261219T101500",
        "review-1.md",
        "major: Missing type annotation",
    )
    write_finding(state, "flow-a@one", "issues", "qa-1.md", "major: Missing type annotation on x")
    write_finding(state, "flow-a@one", "r3", "review-2.md", "major: Missing type annotation on y")

    code = main(["drain-patterns", "--flow-state-dir", str(state)])

    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "3 finding(s) in all flows" in out
    assert "3x  [typing] typing" in out

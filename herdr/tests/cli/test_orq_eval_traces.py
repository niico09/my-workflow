"""herdr-orq eval-traces end to end: cases, real-flow state, exit codes and --capture."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.adapters.trace_case_file import load_trace_cases
from herdr_kit.cli.exit_codes import EXIT_CHECK_FAILED, EXIT_OK, EXIT_USAGE
from herdr_kit.cli.orq import main

if TYPE_CHECKING:
    import pytest


def write_flow(root: Path, key: str, *lines: str) -> None:
    flow = root / key
    flow.mkdir(parents=True)
    (flow / "events.jsonl").write_text("".join(f"{line}\n" for line in lines))


def event(action: str, result: str, at: str = "2026-01-05T10:00:00+00:00") -> str:
    return json.dumps({"at": at, "actor": "dev", "action": action, "result": result})


GOOD = (event("tests", "ok"), event("review", "pass"), event("worktree", "ok"))
DIRTY = (event("tests", "ok"), event("review", "pass"), event("worktree", "issue"))


def run(root: Path, *extra: str) -> list[str]:
    return ["eval-traces", "--flow-state-dir", str(root), "--no-cases", *extra]


def test_a_clean_flow_exits_zero_and_n_d_does_not_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_flow(tmp_path, "demo", *GOOD)
    assert main(run(tmp_path)) == EXIT_OK
    out = capsys.readouterr().out
    assert "1 flow(s) with events" in out
    assert "tests-before-ready=pass" in out
    assert "token-budget=n/d" in out


def test_a_failing_flow_exits_non_zero_and_says_why(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_flow(tmp_path, "ok", *GOOD)
    write_flow(tmp_path, "dirty", *DIRTY)
    assert main(run(tmp_path)) == EXIT_CHECK_FAILED
    assert (
        "clean-worktree-on-close: git status --porcelain was not clean" in capsys.readouterr().out
    )


def test_strict_turns_no_data_into_a_failure(tmp_path: Path) -> None:
    write_flow(tmp_path, "demo", *GOOD)
    assert main(run(tmp_path, "--strict")) == EXIT_CHECK_FAILED


def test_budgets_come_from_the_flags(tmp_path: Path) -> None:
    write_flow(tmp_path, "demo", *GOOD)
    assert main(run(tmp_path, "--max-commands", "3")) == EXIT_OK
    assert main(run(tmp_path, "--max-commands", "2")) == EXIT_CHECK_FAILED
    assert main(run(tmp_path, "--max-commands", "0")) == EXIT_USAGE


def test_flow_filter_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_flow(tmp_path, "ok", *GOOD)
    write_flow(tmp_path, "dirty", *DIRTY)
    assert main(run(tmp_path, "--flow", "ok", "--json")) == EXIT_OK
    document = json.loads(capsys.readouterr().out)
    assert list(document["flows"]) == ["ok"]
    assert document["flow_checks"]["fail"] == 0


def test_the_committed_fixtures_run_green_from_the_repo_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(Path(__file__).parents[2])
    code = main(["eval-traces", "--flow-state-dir", str(tmp_path / "none")])
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "0 not" in out


def test_a_case_that_does_not_give_what_it_expects_fails_the_run(tmp_path: Path) -> None:
    cases = tmp_path / "cases.jsonl"
    line = {
        "schema_version": 1,
        "id": "wrong",
        "source": "local",
        "events": [json.loads(event("review", "blocked"))],
        "expect": {"no-permission-escalation": "pass"},
    }
    cases.write_text(json.dumps(line) + "\n")
    args = ["eval-traces", "--no-flows", "--cases", str(cases)]
    assert main(args) == EXIT_CHECK_FAILED
    cases.write_text("garbage\n")
    assert main(args) == EXIT_CHECK_FAILED


def init_repo(path: Path, ignore: str) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    (path / ".gitignore").write_text(ignore)


def test_capture_turns_a_flow_into_a_local_case_that_then_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "state"
    write_flow(state, "demo", *DIRTY)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_repo(repo, "local/\n")
    out = repo / "local" / "traces.jsonl"
    base = ["eval-traces", "--flow-state-dir", str(state), "--capture", "demo", "--out", str(out)]
    assert main([*base, "--case-id", "fix-dirty", "--note", "manual fix"]) == EXIT_OK
    (case,) = load_trace_cases(out)
    assert case.source == "local"
    assert case.expect["clean-worktree-on-close"] == "fail"
    assert "token-budget" not in case.expect
    assert main([*base, "--case-id", "fix-dirty"]) == EXIT_USAGE
    capsys.readouterr()
    assert main(["eval-traces", "--no-flows", "--cases", str(out)]) == EXIT_OK
    assert "fix-dirty (local)" in capsys.readouterr().out


def test_capture_refuses_a_path_git_does_not_ignore(tmp_path: Path) -> None:
    state = tmp_path / "state"
    write_flow(state, "demo", *GOOD)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_repo(repo, "other/\n")
    out = repo / "local" / "traces.jsonl"
    code = main(
        [
            "eval-traces",
            "--flow-state-dir",
            str(state),
            "--capture",
            "demo",
            "--case-id",
            "x",
            "--out",
            str(out),
        ]
    )
    assert code == EXIT_USAGE
    assert not out.exists()


def test_capture_takes_explicit_expectations_and_validates_them(tmp_path: Path) -> None:
    state = tmp_path / "state"
    write_flow(state, "demo", *GOOD)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_repo(repo, "local/\n")
    out = repo / "local" / "t.jsonl"
    base = [
        "eval-traces",
        "--flow-state-dir",
        str(state),
        "--capture",
        "demo",
        "--case-id",
        "x",
        "--out",
        str(out),
    ]
    assert main([*base, "--expect", "bogus=pass"]) == EXIT_USAGE
    assert main([*base, "--expect", "command-budget=pass"]) == EXIT_OK
    assert load_trace_cases(out)[0].expect == {"command-budget": "pass"}
    assert (
        main(
            [
                "eval-traces",
                "--flow-state-dir",
                str(state),
                "--capture",
                "nope",
                "--case-id",
                "y",
                "--out",
                str(out),
            ]
        )
        == EXIT_USAGE
    )

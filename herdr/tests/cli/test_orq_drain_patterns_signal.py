"""drain-patterns signal cleanup: noise filtering, grouping by repo, PR review comments
read-only through gh, and a local registry of promoted or dismissed patterns."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest

from herdr_kit.cli import orq_drain_patterns as cli
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.cli.orq import main
from herdr_kit.orchestration.domain.drain_patterns import (
    ArchivedFinding,
    is_noise,
    mine_drain_patterns,
)

if TYPE_CHECKING:
    from pathlib import Path


def write_finding(root: Path, flow: str, filename: str, body: str) -> None:
    path = root / flow / "archive" / "r1" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"<!-- herdr-flow role=review diff=abcdef1234567890 -->\n{body}\n")


def finding(text: str, filename: str = "review-1.md") -> ArchivedFinding:
    return ArchivedFinding("demo@x", "r1", filename, "review", "major", text)


@pytest.mark.parametrize(
    ("text", "filename"),
    [
        ("$1", "review-1.md"),
        ("${BODY}", "review-2.md"),
        ("major: redundant comment", "precheck-0123456789abcdef.md"),
        ("minor: anything", "warn-precheck-0123456789abcdef.md"),
        ("minor: anything", "warn-untested-0123456789abcdef.md"),
        ("minor: anything", "warn-scope-0123456789abcdef.md"),
        ("blocker: anything", "qa-tests-0123456789abcdef.md"),
        ("blocker: anything", "qa-spec-0123456789abcdef.md"),
        (
            "warning (no bloquea): el cambio toca código y no trae tests nuevos ni modificados.",
            "review-3.md",
        ),
        ("blocker: el gate qa no puede aprobar este diff sin tests: no hay salida", "review-4.md"),
    ],
)
def test_placeholders_and_flow_generated_notices_are_noise(text: str, filename: str) -> None:
    assert is_noise(finding(text, filename))


def test_a_real_finding_that_mentions_a_placeholder_is_kept() -> None:
    assert not is_noise(finding("major: printf uses $1 without quoting in scripts/run.sh:4"))


@pytest.mark.parametrize(
    "text",
    [
        "minor: spec check: AC2 has no test",
        "minor: scope check: this helper is missing in auth",
        "Scope check: extra file",
    ],
)
def test_a_reviewer_finding_worded_like_a_flow_check_is_kept(text: str) -> None:
    assert not is_noise(finding(text))


def test_patterns_are_grouped_and_printed_by_repo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "flow"
    for flow, name in [("alpha@one", "a.md"), ("alpha@two", "b.md"), ("beta@one", "c.md")]:
        write_finding(state, flow, name, "major: redundant comment restates the code")
    write_finding(state, "beta@two", "d.md", "major: redundant comment restates the code")
    write_finding(state, "alpha@one", "review-9.md", "$1")
    write_finding(state, "alpha@one", "warn-untested-0123456789abcdef.md", "minor: warning")

    assert main(["drain-patterns", "--flow-state-dir", str(state), "--json"]) == EXIT_OK

    document = json.loads(capsys.readouterr().out)
    assert document["ignored_noise"] == 2
    assert [(p["repo"], p["count"]) for p in document["patterns"]] == [("alpha", 2), ("beta", 2)]
    assert all(p["id"].startswith(p["repo"] + ":redundant-comment:") for p in document["patterns"])

    report = mine_drain_patterns([])
    assert report.ignored_noise == 0


def test_promoted_and_dismissed_patterns_stop_resurfacing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "flow"
    registry = tmp_path / "registry.json"
    write_finding(state, "alpha@one", "a.md", "major: redundant comment restates the code")
    write_finding(state, "alpha@two", "b.md", "major: redundant comment restates the code")
    base = ["drain-patterns", "--flow-state-dir", str(state), "--registry", str(registry)]
    assert main([*base, "--json"]) == EXIT_OK
    [pattern] = json.loads(capsys.readouterr().out)["patterns"]

    evidence_file = tmp_path / "evidence.json"
    evidence_file.write_text(
        json.dumps(
            {
                "command": "ruff check --select ACME001",
                "deterministic": True,
                "failed_without_fix": True,
                "passed_with_fix": True,
                "baseline_false_positives": 0,
            }
        ),
        encoding="utf-8",
    )
    promote = [
        *base,
        "--promote",
        pattern["id"],
        "--target",
        "ruff rule ACME001",
        "--evidence-json",
        str(evidence_file),
    ]
    assert main(promote) == EXIT_OK
    assert "promoted -> ruff rule ACME001" in capsys.readouterr().out
    stored = json.loads(registry.read_text(encoding="utf-8"))
    assert stored["patterns"][pattern["id"]]["status"] == "promoted"
    assert stored["patterns"][pattern["id"]]["target"] == "ruff rule ACME001"
    assert stored["patterns"][pattern["id"]]["evidence"]["failed_without_fix"] is True

    assert main([*base, "--json"]) == EXIT_OK
    hidden = json.loads(capsys.readouterr().out)
    assert hidden["patterns"] == []
    assert hidden["hidden_resolved"] == 1

    assert main([*base, "--json", "--include-resolved"]) == EXIT_OK
    assert len(json.loads(capsys.readouterr().out)["patterns"]) == 1

    assert main([*base, "--dismiss", pattern["id"]]) == EXIT_OK
    capsys.readouterr()
    assert json.loads(registry.read_text(encoding="utf-8"))["patterns"][pattern["id"]] == {
        "status": "dismissed"
    }


def test_the_registry_defaults_next_to_the_flow_state_and_honours_the_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state" / "flow"
    write_finding(state, "alpha@one", "a.md", "major: broad exception swallows the error")
    monkeypatch.delenv("HERDR_DRAIN_PATTERNS_REGISTRY", raising=False)

    assert main(["drain-patterns", "--flow-state-dir", str(state), "--dismiss", "x:y:z"]) == EXIT_OK
    assert (tmp_path / "state" / "drain-patterns-registry.json").is_file()

    other = tmp_path / "env-registry.json"
    monkeypatch.setenv("HERDR_DRAIN_PATTERNS_REGISTRY", str(other))
    assert main(["drain-patterns", "--flow-state-dir", str(state), "--dismiss", "a:b:c"]) == EXIT_OK
    assert "a:b:c" in json.loads(other.read_text(encoding="utf-8"))["patterns"]


def test_target_without_promote_is_a_usage_error(tmp_path: Path) -> None:
    args = ["drain-patterns", "--flow-state-dir", str(tmp_path), "--target", "x"]
    assert main(args) == EXIT_USAGE


def fake_gh(
    monkeypatch: pytest.MonkeyPatch,
    *,
    stdout: str = "",
    rc: int = 0,
    error: Exception | None = None,
) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if error is not None:
            raise error
        return subprocess.CompletedProcess(argv, rc, stdout, "gh: not logged in" if rc else "")

    monkeypatch.setattr(cli.subprocess, "run", run)
    return calls


def test_pr_review_comments_are_mined_read_only_and_bot_comments_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "flow"
    write_finding(state, "alpha@one", "a.md", "major: src/a.py:3 swallows the error silently")
    page1 = [
        {
            "id": 1,
            "path": "src/a.py",
            "body": "This swallows the error silently.",
            "user": {"type": "User"},
        },
        {"id": 2, "path": "src/b.py", "body": "bot note", "user": {"type": "Bot"}},
    ]
    page2 = [
        {"id": 3, "path": "src/c.py", "body": "broad exception here", "user": {"type": "User"}}
    ]
    calls = fake_gh(monkeypatch, stdout=json.dumps(page1) + json.dumps(page2))

    args = ["drain-patterns", "--flow-state-dir", str(state), "--pr-comments", "acme/alpha"]
    assert main([*args, "--json"]) == EXIT_OK

    document = json.loads(capsys.readouterr().out)
    assert document["total_findings"] == 3
    assert calls == [["gh", "api", "--paginate", "repos/acme/alpha/pulls/comments?per_page=100"]]
    [pattern] = document["patterns"]
    assert pattern["repo"] == "alpha"
    assert pattern["count"] == 3


@pytest.mark.parametrize(
    "gh",
    [
        {"rc": 1},
        {"error": FileNotFoundError("gh")},
        {"stdout": "<html>not json"},
    ],
)
def test_unavailable_gh_only_adds_a_note(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    gh: dict[str, object],
) -> None:
    state = tmp_path / "flow"
    write_finding(state, "alpha@one", "a.md", "major: redundant comment restates the code")
    write_finding(state, "alpha@two", "b.md", "major: redundant comment restates the code")
    rc = gh.get("rc", 0)
    error = gh.get("error")
    stdout = gh.get("stdout", "")
    assert isinstance(rc, int)
    assert error is None or isinstance(error, Exception)
    assert isinstance(stdout, str)
    fake_gh(monkeypatch, stdout=stdout, rc=rc, error=error)

    args = ["drain-patterns", "--flow-state-dir", str(state), "--pr-comments", "acme/alpha"]
    assert main(args) == EXIT_OK

    out = capsys.readouterr().out
    assert "1 pattern(s)" in out
    assert "note: --pr-comments acme/alpha" in out


def test_a_malformed_repo_is_reported_without_calling_gh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = fake_gh(monkeypatch)

    args = ["drain-patterns", "--flow-state-dir", str(tmp_path), "--pr-comments", "alpha"]
    assert main(args) == EXIT_OK

    assert calls == []
    assert "expected OWNER/REPO" in capsys.readouterr().out

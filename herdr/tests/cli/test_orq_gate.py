"""``herdr-orq gate`` on run folders written the way herdr-orq writes them."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from support.run_journals import call, read_only_deps, write_run

from herdr_kit.adapters.fs_run_store import FilesystemRunStore
from herdr_kit.cli.exit_codes import EXIT_INSUFFICIENT, EXIT_NOT_PROMOTED, EXIT_OK, EXIT_USAGE
from herdr_kit.cli.orq import main

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

BASE = "builtin@1.0.0+aaaa1111"
CAND = "variant@2.0.0+bbbb2222"
FAILED = ("verification", {"verdict": "failed", "report": "/x/report.md"})
PASSED = ("verification", {"verdict": "passed", "report": "/x/report.md"})


def gate(parent: Path, *argv: str) -> int:
    args = ["gate", "--baseline", BASE, "--candidate", CAND, *argv, "--parent", str(parent)]
    return main(args, read_only_deps())


def write_runs(parent: Path, harness: str, count: int, verdict: tuple[str, dict[str, str]]) -> None:
    for n in range(count):
        write_run(parent, f"{harness.split('@', maxsplit=1)[0]}{n}", n, call(harness), verdict)


def test_gate_promotes_a_candidate_with_a_lower_failure_rate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_runs(tmp_path, BASE, 3, FAILED)
    write_runs(tmp_path, CAND, 3, PASSED)

    assert gate(tmp_path) == EXIT_OK

    out = capsys.readouterr().out
    assert f"baseline {BASE}: 3 run(s)" in out
    assert f"candidate {CAND}: 3 run(s)" in out
    assert "verification failed: 3/3 (100%) -> 0/3 (0%)  improved" in out
    assert "planning failed: 0/3 (0%) -> 0/3 (0%)  unchanged" in out
    assert "capped: n/d -> n/d  not_comparable" in out
    assert out.rstrip().endswith("verdict: promote (1 improved, 0 regressed)")


def test_gate_rejects_a_regression(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_runs(tmp_path, BASE, 3, PASSED)
    write_runs(tmp_path, CAND, 3, FAILED)

    assert gate(tmp_path) == EXIT_NOT_PROMOTED
    assert "verdict: reject (0 improved, 1 regressed)" in capsys.readouterr().out


def test_gate_without_improvement_is_not_promoted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_runs(tmp_path, BASE, 3, PASSED)
    write_runs(tmp_path, CAND, 3, PASSED)

    assert gate(tmp_path) == EXIT_NOT_PROMOTED
    assert "verdict: no_improvement" in capsys.readouterr().out


def test_gate_with_too_few_runs_is_insufficient_and_min_runs_changes_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_runs(tmp_path, BASE, 2, FAILED)
    write_runs(tmp_path, CAND, 2, PASSED)

    assert gate(tmp_path) == EXIT_INSUFFICIENT
    assert "verdict: insufficient (needs 3 run(s) per harness)" in capsys.readouterr().out

    assert gate(tmp_path, "--min-runs", "2") == EXIT_OK


def test_gate_json_has_the_same_data(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_runs(tmp_path, BASE, 3, FAILED)
    write_runs(tmp_path, CAND, 3, PASSED)

    assert gate(tmp_path, "--json") == EXIT_OK

    document = json.loads(capsys.readouterr().out)
    assert document["verdict"] == "promote"
    assert document["baseline_runs"] == 3
    assert document["min_runs"] == 3
    verification = next(m for m in document["metrics"] if m["name"] == "verification_failed")
    assert verification["baseline"] == {"count": 3, "of": 3, "rate": 1.0}
    assert verification["outcome"] == "improved"
    assert document["skipped"] == []


def test_gate_refuses_the_same_id(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["gate", "--baseline", BASE, "--candidate", BASE, "--parent", str(tmp_path)]

    assert main(args, read_only_deps()) == EXIT_USAGE
    assert "must be different harness ids" in capsys.readouterr().err


def test_gate_lists_an_unreadable_journal_and_changes_nothing_on_disk(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_runs(tmp_path, BASE, 3, FAILED)
    write_runs(tmp_path, CAND, 3, PASSED)
    broken = write_run(tmp_path, "broken", 9, call(CAND))
    (FilesystemRunStore(tmp_path).run_dir(broken) / "events.jsonl").write_text("{oops\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    assert gate(tmp_path) == EXIT_OK

    assert f"{broken}  unreadable journal (skipped)" in capsys.readouterr().out
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before

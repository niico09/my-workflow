"""Offline unit tests for executable-evidence admission in drain-patterns."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.cli.orq import main
from herdr_kit.orchestration.domain.drain_patterns import (
    AdmissionCriteria,
    ArchivedFinding,
    EvidenceCheck,
    RegistryEntry,
    evaluate_admission,
    hide_resolved,
    mine_drain_patterns,
    parse_registry,
    render_registry,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _write_finding(state: Path, flow: str, round_name: str, name: str, body: str) -> None:
    folder = state / flow / "archive" / round_name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(body, encoding="utf-8")


def test_admission_requires_failing_without_fix_and_passing_with_fix() -> None:
    good = EvidenceCheck(
        command="pytest tests/test_reg.py",
        failed_without_fix=True,
        passed_with_fix=True,
        deterministic=True,
        baseline_false_positives=0,
    )
    assert evaluate_admission(good).admitted is True

    missing = evaluate_admission(None)
    assert missing.admitted is False
    assert any("missing executable evidence" in r for r in missing.reasons)

    no_fail = evaluate_admission(
        EvidenceCheck(command="ruff check", failed_without_fix=False, passed_with_fix=True)
    )
    assert no_fail.admitted is False
    assert any("did not fail" in r for r in no_fail.reasons)

    no_pass = evaluate_admission(
        EvidenceCheck(command="ruff check", failed_without_fix=True, passed_with_fix=False)
    )
    assert no_pass.admitted is False
    assert any("did not pass" in r for r in no_pass.reasons)

    flaky = evaluate_admission(
        EvidenceCheck(
            command="pytest",
            failed_without_fix=True,
            passed_with_fix=True,
            deterministic=False,
        )
    )
    assert flaky.admitted is False
    assert any("not deterministic" in r for r in flaky.reasons)

    fp = evaluate_admission(
        EvidenceCheck(
            command="ruff check",
            failed_without_fix=True,
            passed_with_fix=True,
            baseline_false_positives=2,
        )
    )
    assert fp.admitted is False
    assert any("baseline false positives" in r for r in fp.reasons)


def test_admission_enforces_min_rounds_and_occurrences() -> None:
    findings = [
        ArchivedFinding("alpha@wt1", "round-1", "a.md", "qa", "major", "broad except swallows"),
        ArchivedFinding("alpha@wt1", "round-1", "b.md", "qa", "major", "broad except swallows"),
    ]
    [pattern] = mine_drain_patterns(findings, min_count=2).patterns
    evidence = EvidenceCheck(
        command="ruff check --select BLE001",
        failed_without_fix=True,
        passed_with_fix=True,
    )
    decision = evaluate_admission(
        evidence,
        criteria=AdmissionCriteria(min_occurrences=2, min_rounds=2),
        pattern=pattern,
    )
    assert decision.admitted is False
    assert any("distinct rounds/flows" in r for r in decision.reasons)


def test_registry_roundtrips_evidence_and_rejected_reasons() -> None:
    reg = {
        "alpha:typing:11111111": RegistryEntry(
            status="promoted",
            target="pyright strict",
            evidence=EvidenceCheck(
                command="pyright",
                failed_without_fix=True,
                passed_with_fix=True,
                exit_code_without_fix=1,
                exit_code_with_fix=0,
            ),
        ),
        "alpha:other:22222222": RegistryEntry(
            status="rejected",
            target="custom lint",
            rejection_reasons=("evidence check did not fail on code without the fix",),
        ),
    }
    parsed = parse_registry(render_registry(reg))
    assert parsed == reg

    report = mine_drain_patterns([])
    hidden = hide_resolved(report, parsed)
    assert len(hidden.rejected) == 1
    rejected_doc = hidden.to_document()["rejected"]
    assert isinstance(rejected_doc, list)
    assert rejected_doc[0]["id"] == "alpha:other:22222222"


def test_cli_promote_runs_evidence_cmd_and_records_rejections(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "flow"
    registry = tmp_path / "registry.json"
    _write_finding(state, "alpha@one", "round-1", "a.md", "major: redundant comment restates code")
    _write_finding(state, "alpha@two", "round-2", "b.md", "major: redundant comment restates code")
    base = ["drain-patterns", "--flow-state-dir", str(state), "--registry", str(registry)]
    assert main([*base, "--json"]) == EXIT_OK
    [pattern] = json.loads(capsys.readouterr().out)["patterns"]

    # Without evidence -> rejected and persisted with reason
    assert main([*base, "--promote", pattern["id"], "--target", "ruff rule X"]) == EXIT_USAGE
    assert "rejected" in capsys.readouterr().out
    stored = json.loads(registry.read_text(encoding="utf-8"))
    assert stored["patterns"][pattern["id"]]["status"] == "rejected"
    assert stored["patterns"][pattern["id"]]["rejection_reasons"]

    # With real check failing on without-fix-dir and passing on with-fix-dir + baseline-dir
    without_dir = tmp_path / "without"
    with_dir = tmp_path / "with"
    baseline_dir = tmp_path / "baseline"
    for d in (without_dir, with_dir, baseline_dir):
        d.mkdir()
    (without_dir / "bad.txt").write_text("BAD_PATTERN\n", encoding="utf-8")
    (with_dir / "good.txt").write_text("ok\n", encoding="utf-8")
    (baseline_dir / "clean.txt").write_text("clean\n", encoding="utf-8")
    check_script = tmp_path / "check.py"
    check_script.write_text(
        "import pathlib, sys\n"
        "bad = any('BAD_PATTERN' in p.read_text() for p in pathlib.Path('.').glob('*.txt'))\n"
        "sys.exit(1 if bad else 0)\n",
        encoding="utf-8",
    )
    cmd = f"python3 {check_script}"

    rc = main(
        [
            *base,
            "--promote",
            pattern["id"],
            "--target",
            "ruff rule X",
            "--evidence-cmd",
            cmd,
            "--without-fix-dir",
            str(without_dir),
            "--with-fix-dir",
            str(with_dir),
            "--baseline-dir",
            str(baseline_dir),
            "--min-rounds",
            "2",
        ]
    )
    assert rc == EXIT_OK
    assert "promoted -> ruff rule X" in capsys.readouterr().out
    stored = json.loads(registry.read_text(encoding="utf-8"))
    entry = stored["patterns"][pattern["id"]]
    assert entry["status"] == "promoted"
    assert entry["evidence"]["failed_without_fix"] is True
    assert entry["evidence"]["passed_with_fix"] is True
    assert entry["evidence"]["baseline_false_positives"] == 0

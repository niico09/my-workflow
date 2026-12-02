"""verdict / gate / review --dry-run: the pre-commit contract keyed by the candidate diff hash."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path
    from types import ModuleType

    from conftest import Sandbox


@pytest.fixture
def repo(inprocess: Sandbox) -> Path:
    return inprocess.git_repo()


@pytest.fixture
def diff_hash(legacy: ModuleType, repo: Path) -> str:
    return legacy.candidate_hash(str(repo))


def test_candidate_hash_is_16_hex_and_ignores_staging(
    legacy: ModuleType, inprocess: Sandbox, repo: Path, diff_hash: str
) -> None:
    assert re.fullmatch(r"[0-9a-f]{16}", diff_hash)
    inprocess.git(repo, "add", "-A")
    assert legacy.candidate_hash(str(repo)) == diff_hash
    (repo / "new.txt").write_text("untracked counts too\n")
    assert legacy.candidate_hash(str(repo)) != diff_hash


def test_has_candidate_is_false_on_a_clean_tree(
    legacy: ModuleType, inprocess: Sandbox, repo: Path
) -> None:
    assert legacy.has_candidate(str(repo))
    inprocess.git(repo, "commit", "-qam", "two")
    assert not legacy.has_candidate(str(repo))


def test_verdict_records_pass_and_fail(sandbox: Sandbox) -> None:
    passed = sandbox.run("verdict", "demo", "qa", "0123456789abcdef", "--pass")
    failed = sandbox.run("verdict", "demo#2", "review", "0123456789abcdef", "--fail")

    assert (passed.returncode, failed.returncode) == (0, 0)
    assert passed.stdout == "demo: qa -> pass @ 0123456789abcdef\n"
    assert (sandbox.flow_dir("demo") / "verdicts" / "qa.0123456789abcdef").read_text() == "pass\n"
    verdict = sandbox.flow_dir("demo#2") / "verdicts" / "review.0123456789abcdef"
    assert verdict.read_text() == "fail\n"


@pytest.mark.parametrize(
    ("role", "diff", "message"),
    [
        ("qa", "0123", "diff hash must be 16 hex chars, got '0123'"),
        ("qa", "0123456789ABCDEF", "diff hash must be 16 hex chars"),
        ("perf", "0123456789abcdef", "unknown gate 'perf'"),
    ],
)
def test_verdict_rejects_bad_input(sandbox: Sandbox, role: str, diff: str, message: str) -> None:
    proc = sandbox.run("verdict", "demo", role, diff, "--pass")

    assert proc.returncode == 1
    assert message in proc.stderr


def test_gate_blocks_without_verdicts(sandbox: Sandbox, repo: Path, diff_hash: str) -> None:
    proc = sandbox.run("gate", "demo", "--cwd", str(repo))

    assert proc.returncode == 4
    assert proc.stderr == (
        f"herdr-flow gate: commit bloqueado (demo, diff {diff_hash}). sin review: qa, review; "
        "fail: -; hallazgos pendientes: 0. La review corre sola (watcher); esperá el OK.\n"
    )


def test_gate_passes_when_every_gate_passed_this_exact_diff(
    sandbox: Sandbox, repo: Path, diff_hash: str
) -> None:
    for role in ("qa", "review"):
        assert sandbox.run("verdict", "demo", role, diff_hash, "--pass").returncode == 0

    proc = sandbox.run("gate", "demo", "--cwd", str(repo))

    assert proc.returncode == 0
    assert proc.stdout == f"herdr-flow gate: ok, diff {diff_hash} aprobado por qa, review\n"


def test_gate_blocks_on_fail_verdict(sandbox: Sandbox, repo: Path, diff_hash: str) -> None:
    sandbox.run("verdict", "demo", "qa", diff_hash, "--pass")
    sandbox.run("verdict", "demo", "review", diff_hash, "--fail")

    proc = sandbox.run("gate", "demo", "--cwd", str(repo))

    assert proc.returncode == 4
    assert "sin review: -; fail: review; hallazgos pendientes: 0." in proc.stderr


def test_gate_blocks_on_pending_findings(sandbox: Sandbox, repo: Path, diff_hash: str) -> None:
    for role in ("qa", "review"):
        sandbox.run("verdict", "demo", role, diff_hash, "--pass")
    sandbox.run("post", "demo", "qa", "-m", "minor thing")

    proc = sandbox.run("gate", "demo", "--cwd", str(repo))

    assert proc.returncode == 4
    assert "hallazgos pendientes: 1." in proc.stderr


def test_gate_blocks_when_the_diff_changed_after_review(
    sandbox: Sandbox, repo: Path, diff_hash: str
) -> None:
    for role in ("qa", "review"):
        sandbox.run("verdict", "demo", role, diff_hash, "--pass")
    (repo / "app.txt").write_text("changed after review\n")

    proc = sandbox.run("gate", "demo", "--cwd", str(repo))

    assert proc.returncode == 4
    assert "sin review: qa, review" in proc.stderr


def test_review_dry_run_prints_one_brief_per_gate(
    sandbox: Sandbox, repo: Path, diff_hash: str
) -> None:
    state = sandbox.flow_dir("demo")
    state.mkdir(parents=True)
    (state / "cwd").write_text(f"{repo}\n")

    proc = sandbox.run("review", "demo", "--dry-run")

    assert proc.returncode == 0
    assert f"[Herdr flow] repo=demo rol=qa ronda=0 diff={diff_hash}" in proc.stdout
    assert f"[Herdr flow] repo=demo rol=review ronda=0 diff={diff_hash}" in proc.stdout
    assert proc.stdout.endswith(
        f"[dry run] no se envió nada; el diff {diff_hash} sigue sin revisar\n"
    )
    assert sandbox.calls() == []


def test_review_skips_a_diff_already_fully_reviewed(
    sandbox: Sandbox, repo: Path, diff_hash: str
) -> None:
    state = sandbox.flow_dir("demo")
    state.mkdir(parents=True)
    (state / "cwd").write_text(f"{repo}\n")
    for role in ("qa", "review"):
        sandbox.run("verdict", "demo", role, diff_hash, "--fail")

    proc = sandbox.run("review", "demo")

    assert (proc.returncode, proc.stdout) == (0, f"demo: diff {diff_hash} ya revisado\n")
    assert sandbox.calls() == []

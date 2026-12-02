"""NodeE2eTestAnalyzer: the shipped Node script, run for real on fixture tests (allowed
ones pass, each rejected one breaks its named rule), and its answer validated so any
failure rejects the test."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from support.node_guard import TYPESCRIPT_FROM, needs_typescript

from herdr_kit.adapters.node_test_analyzer import NodeE2eTestAnalyzer, parse_report
from herdr_kit.verification.application.ports import GuardError

FIXTURES = Path(__file__).parent.parent / "fixtures" / "e2e_guard"
TEST = "tests/agregar-favoritos.e2e.ts"
ALLOWED = sorted((FIXTURES / "allowed").glob("*.ts"))
REJECTED = sorted((FIXTURES / "rejected").glob("*.ts"))


def worktree_with(tmp_path: Path, text: str) -> Path:
    """A front worktree with the shared helper and ``text`` as the run's test."""
    worktree = tmp_path / "acme-fe"
    shutil.copytree(FIXTURES / "helpers", worktree / "tests" / "helpers")
    (worktree / TEST).write_text(text, encoding="utf-8")
    return worktree


def analyze(tmp_path: Path, text: str) -> tuple[str, ...]:
    worktree = worktree_with(tmp_path, text)
    analyzer = NodeE2eTestAnalyzer(typescript_from=TYPESCRIPT_FROM)
    return tuple(f.rule for f in analyzer.analyze(str(worktree), TEST))


@needs_typescript
@pytest.mark.parametrize("fixture", ALLOWED, ids=lambda p: p.stem)
def test_a_typical_e2e_test_passes(tmp_path: Path, fixture: Path) -> None:
    assert analyze(tmp_path, fixture.read_text(encoding="utf-8")) == ()


@needs_typescript
@pytest.mark.parametrize("fixture", REJECTED, ids=lambda p: p.stem)
def test_each_rule_rejects_its_fixture(tmp_path: Path, fixture: Path) -> None:
    rule = fixture.stem.split("--")[0]

    assert rule in analyze(tmp_path, fixture.read_text(encoding="utf-8"))


@needs_typescript
def test_a_long_literal_is_an_encoded_payload(tmp_path: Path) -> None:
    text = f"import {{ test }} from 'e2e';\nconst blob = '{'A' * 3000}';\ntest(blob, () => {{}});\n"

    assert analyze(tmp_path, text) == ("encoded-payload",)


@needs_typescript
def test_findings_name_the_file_line_and_snippet(tmp_path: Path) -> None:
    text = (FIXTURES / "rejected" / "banned-global--process-env.ts").read_text(encoding="utf-8")
    worktree = worktree_with(tmp_path, text)

    [finding] = NodeE2eTestAnalyzer(typescript_from=TYPESCRIPT_FROM).analyze(str(worktree), TEST)

    assert finding.file == TEST
    assert finding.line == 6
    assert "process.env.E2E_USER" in finding.snippet


@needs_typescript
def test_a_symlinked_test_file_cannot_be_analyzed(tmp_path: Path) -> None:
    worktree = worktree_with(tmp_path, "")
    (worktree / TEST).unlink()
    (worktree / TEST).symlink_to(FIXTURES / "allowed" / "browser-evaluate.ts")

    with pytest.raises(GuardError, match="not a regular file"):
        NodeE2eTestAnalyzer(typescript_from=TYPESCRIPT_FROM).analyze(str(worktree), TEST)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_without_typescript_the_guard_fails_closed(tmp_path: Path) -> None:
    worktree = worktree_with(tmp_path, "export {};\n")
    (tmp_path / "empty").mkdir()

    with pytest.raises(GuardError, match="typescript cannot be loaded"):
        NodeE2eTestAnalyzer(typescript_from=str(tmp_path / "empty")).analyze(str(worktree), TEST)


def test_without_node_the_guard_fails_closed(tmp_path: Path) -> None:
    analyzer = NodeE2eTestAnalyzer(node=str(tmp_path / "no-node"))

    with pytest.raises(GuardError, match="node not found"):
        analyzer.analyze(str(worktree_with(tmp_path, "")), TEST)


def test_a_timeout_fails_closed(tmp_path: Path) -> None:
    def hangs(*_args: object, **_kwargs: object) -> object:
        raise subprocess.TimeoutExpired("node", 30)

    with pytest.raises(GuardError, match="timed out"):
        NodeE2eTestAnalyzer(hangs).analyze(str(tmp_path), TEST)  # type: ignore[arg-type]


VALID = {"guard": "herdr-kit-e2e-test-guard", "version": 1, "typescript": "5.9.3"}


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "not json",
        json.dumps({**VALID, "findings": [], "extra": True}),
        json.dumps({**VALID, "version": 2, "findings": []}),
        json.dumps({**VALID, "guard": "other", "findings": []}),
        json.dumps({**VALID, "findings": [{"rule": "Bad Rule", "line": 1, "snippet": ""}]}),
        json.dumps({**VALID, "findings": [{"rule": "eval", "line": 0, "snippet": ""}]}),
        json.dumps({**VALID}),
        "x" * (1 << 21),
    ],
)
def test_a_malformed_answer_fails_closed(answer: str) -> None:
    with pytest.raises(GuardError):
        parse_report(answer, TEST)


def test_a_valid_answer_becomes_findings() -> None:
    answer = json.dumps({**VALID, "findings": [{"rule": "eval", "line": 3, "snippet": "eval(x)"}]})

    [finding] = parse_report(answer, TEST)

    assert (finding.rule, finding.file, finding.line, finding.snippet) == (
        "eval",
        TEST,
        3,
        "eval(x)",
    )


def test_the_script_ships_inside_the_package() -> None:
    from importlib.resources import files  # noqa: PLC0415

    from herdr_kit.adapters.node_test_analyzer import SCRIPT  # noqa: PLC0415

    script = files("herdr_kit.adapters").joinpath(SCRIPT)
    assert script.is_file()
    assert "version 1" in script.read_text(encoding="utf-8")

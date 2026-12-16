"""A gate cannot pass in a vacuum: 0 tests, fewer than the base, or none at all fail it.

Packaged CLI only. The profile key ``tests`` opts a gate in: ``required`` (qa) backs a
``pass`` with a test run, ``warn`` (review) turns code without tests into a minor finding.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from support.sandbox import PACKAGE_COMMAND, Sandbox, default_config

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli._legacy_flow import build_brief, candidate_hash, record_worktree
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.flow.domain.events import parse_log

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    box = Sandbox(tmp_path, PACKAGE_COMMAND)
    config = default_config(box.checkout)
    config["defaults"]["gate_profiles"] = {"qa": {"tests": "required"}, "review": {"tests": "warn"}}
    box.write_config(config)
    return box


class Flow:
    """One flow whose checkout holds an uncommitted change."""

    def __init__(self, box: Sandbox, files: dict[str, str]) -> None:
        self.box = box
        self.repo = box.git_repo()
        self.dir = box.flow_dir("demo")
        self.dir.mkdir(parents=True)
        (self.dir / "cwd").write_text(f"{self.repo}\n", encoding="utf-8")
        for name, text in files.items():
            (self.repo / name).write_text(text, encoding="utf-8")
        self.hash = candidate_hash(str(self.repo))

    def verdict(self, role: str, *rest: str, output: str | None = None):  # noqa: ANN201
        args = ["verdict", "demo", role, self.hash, *rest]
        if output is not None:
            path = self.box.root / "tests-output.txt"
            path.write_text(output, encoding="utf-8")
            args += ["--tests-output", str(path)]
        return self.box.run(*args)

    def stored(self, role: str) -> str:
        return (self.dir / "verdicts" / f"{role}.{self.hash}").read_text(encoding="utf-8").strip()

    def events(self) -> list[tuple[str, str, str]]:
        text = (self.dir / "events.jsonl").read_text(encoding="utf-8")
        return [(e.actor, e.action, e.result) for e in parse_log(text)]

    def inbox(self) -> list[str]:
        return (
            sorted(p.name for p in (self.dir / "inbox").glob("*.md"))
            if (self.dir / "inbox").is_dir()
            else []
        )


def code_flow(box: Sandbox) -> Flow:
    return Flow(box, {"mod.py": "x = 1\n"})


def test_zero_tests_turn_a_pass_into_a_fail_with_a_finding(sandbox: Sandbox) -> None:
    flow = code_flow(sandbox)

    proc = flow.verdict("qa", "--pass", output="no tests ran in 0.01s\n")

    assert proc.returncode == EXIT_OK
    assert flow.stored("qa") == "fail"
    assert "se ejecutaron 0 tests" in proc.stderr
    assert flow.inbox() == [f"qa-tests-{flow.hash}.md"]
    assert ("qa", "tests", "fail") in flow.events()
    assert flow.events()[-1] == ("qa", "verdict", "fail")


def test_a_pass_without_any_test_output_fails_closed(sandbox: Sandbox) -> None:
    flow = code_flow(sandbox)

    flow.verdict("qa", "--pass")

    assert flow.stored("qa") == "fail"


def test_n_tests_pass_and_set_the_base(sandbox: Sandbox) -> None:
    flow = code_flow(sandbox)

    proc = flow.verdict("qa", "--pass", output="12 passed, 1 skipped in 1.0s\n")

    assert flow.stored("qa") == "pass"
    assert "12 tests ejecutados" in proc.stdout
    assert (flow.dir / "test_baseline").read_text(encoding="utf-8") == "12\n"
    assert ("qa", "tests", "ok") in flow.events()
    assert flow.inbox() == []


def test_n_minus_one_tests_fail_against_the_base_from_main(sandbox: Sandbox) -> None:
    flow = code_flow(sandbox)
    main_run = sandbox.root / "main-run.txt"
    main_run.write_text("12 passed in 1.0s\n", encoding="utf-8")
    saved = sandbox.run("tests-baseline", "demo", "--tests-output", str(main_run))
    assert (saved.returncode, saved.stdout) == (EXIT_OK, "demo: base de tests = 12\n")

    proc = flow.verdict("qa", "--pass", output="11 passed in 1.0s\n")

    assert flow.stored("qa") == "fail"
    assert "11 tests y la base ejecuta 12" in proc.stderr


def test_a_later_pass_with_more_tests_raises_the_base_and_never_lowers_it(
    sandbox: Sandbox,
) -> None:
    flow = code_flow(sandbox)
    flow.verdict("qa", "--pass", output="12 passed in 1s\n")
    flow.verdict("qa", "--pass", output="15 passed in 1s\n")
    assert (flow.dir / "test_baseline").read_text(encoding="utf-8") == "15\n"

    flow.verdict("qa", "--pass", output="12 passed in 1s\n")

    assert flow.stored("qa") == "fail"
    assert (flow.dir / "test_baseline").read_text(encoding="utf-8") == "15\n"


def test_a_change_that_only_touches_docs_needs_no_tests(sandbox: Sandbox) -> None:
    flow = Flow(sandbox, {"README.md": "# demo\n"})

    flow.verdict("qa", "--pass")

    assert flow.stored("qa") == "pass"
    assert ("qa", "tests", "waived") in flow.events()


def test_reset_forgets_the_base_of_the_task_that_ended(sandbox: Sandbox) -> None:
    flow = code_flow(sandbox)
    flow.verdict("qa", "--pass", output="12 passed in 1s\n")

    assert sandbox.run("reset", "demo").returncode == EXIT_OK

    assert not (flow.dir / "test_baseline").exists()


def test_tests_baseline_refuses_an_output_it_cannot_trust(sandbox: Sandbox) -> None:
    code_flow(sandbox)
    for text in ("no tests ran in 0.01s\n", "all green!\n"):
        path = sandbox.root / "bad.txt"
        path.write_text(text, encoding="utf-8")

        proc = sandbox.run("tests-baseline", "demo", "--tests-output", str(path))

        assert proc.returncode == EXIT_USAGE
        assert not (sandbox.flow_dir("demo") / "test_baseline").exists()


def test_tests_baseline_reads_stdin(sandbox: Sandbox) -> None:
    code_flow(sandbox)

    proc = sandbox.run("tests-baseline", "demo", "--tests-output", "-", stdin="7 passed in 1s\n")

    assert proc.returncode == EXIT_OK
    assert (sandbox.flow_dir("demo") / "test_baseline").read_text(encoding="utf-8") == "7\n"


def test_review_warns_about_code_without_tests_and_never_fails_on_it(sandbox: Sandbox) -> None:
    flow = code_flow(sandbox)

    proc = flow.verdict("review", "--pass")

    assert proc.returncode == EXIT_OK
    assert flow.stored("review") == "pass"
    assert "warning (no bloquea)" in proc.stderr
    assert flow.inbox() == [f"warn-untested-{flow.hash}.md"]
    assert "minor:" in (flow.dir / "inbox" / f"warn-untested-{flow.hash}.md").read_text()
    assert ("review", "tests", "issue") in flow.events()


@pytest.mark.parametrize(
    "files",
    [
        {"README.md": "# docs only\n"},
        {"config.toml": "a = 1\n"},
        {"mod.py": "x = 1\n", "tests/test_mod.py": "def test_x(): ...\n"},
    ],
    ids=["docs", "config", "code-with-tests"],
)
def test_review_says_nothing_when_docs_config_or_tests_come_with_the_change(
    sandbox: Sandbox, files: dict[str, str]
) -> None:
    (sandbox.root / "repo").mkdir(exist_ok=True) if False else None
    flow = Flow(sandbox, {})
    for name, text in files.items():
        target = flow.repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    flow.hash = candidate_hash(str(flow.repo))

    proc = flow.verdict("review", "--pass")

    assert "warning" not in proc.stderr
    assert flow.inbox() == []


def test_the_brief_teaches_the_test_evidence_only_to_a_gate_that_needs_it() -> None:
    repo = {"name": "demo"}
    plain = build_brief(repo, "qa", 0, {"focus": "x"}, "/w", "0123456789abcdef")
    strict = build_brief(
        repo, "qa", 0, {"focus": "x", "tests": "required"}, "/w", "0123456789abcdef"
    )

    assert "--tests-output" not in plain
    assert "--tests-output /tmp/herdr-tests-0123456789abcdef.txt" in strict
    assert "0 tests ejecutados" in strict


@pytest.mark.parametrize(("dirty", "result"), [(False, "ok"), (True, "fail")])
def test_closing_a_flow_journals_whether_git_status_is_clean(
    tmp_path: Path, dirty: bool, result: str
) -> None:
    box = Sandbox(tmp_path, PACKAGE_COMMAND)
    repo = box.git_repo()
    box.git(repo, "commit", "-qam", "all in")
    if dirty:
        (repo / "left-over.txt").write_text("x\n", encoding="utf-8")
    state = FilesystemFlowState(box.state_dir, "demo")
    state.root.mkdir(parents=True)
    state.cwd_file.write_text(f"{repo}\n", encoding="utf-8")

    record_worktree(state, {"name": "demo"})

    events = parse_log(state.events_file.read_text(encoding="utf-8"))
    assert [(e.actor, e.action, e.result) for e in events] == [("flow", "worktree", result)]


def test_a_gate_without_the_profile_key_behaves_as_before(tmp_path: Path) -> None:
    box = Sandbox(tmp_path, PACKAGE_COMMAND)
    flow = code_flow(box)

    flow.verdict("qa", "--pass")

    assert flow.stored("qa") == "pass"
    assert not flow.inbox()

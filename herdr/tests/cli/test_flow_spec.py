"""Spec-anchored gates: a gate profile with `"spec": "required"` judges the diff against
the task's acceptance criteria, and `verdict --spec-unmet N` (N > 0) cannot pass.

Opt-in and backward compatible: without the profile key, without a stored task, or with a
task that has no acceptance criteria, briefs and verdicts are exactly as before.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from support.prompt_golden import assert_prompt_golden
from support.sandbox import PACKAGE_COMMAND, Sandbox, default_config

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli._legacy_flow import build_brief, candidate_hash
from herdr_kit.cli.exit_codes import EXIT_OK

if TYPE_CHECKING:
    from pathlib import Path

TASK = (
    "# Task t1\n\n## Contexto\n\nAdd login.\n\n## Acceptance criteria\n\n"
    "- [ ] a valid password opens a session\n"
    "- [ ] a wrong password shows an error and opens no session\n"
)


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    box = Sandbox(tmp_path, PACKAGE_COMMAND)
    config = default_config(box.checkout)
    config["defaults"]["gate_profiles"] = {
        "qa": {"focus": "correctness", "spec": "required"},
        "review": {"focus": "design", "spec": "required"},
    }
    box.write_config(config)
    return box


class Flow:
    def __init__(self, box: Sandbox, task: str | None) -> None:
        self.box = box
        self.repo = box.git_repo()
        self.dir = box.flow_dir("demo")
        self.dir.mkdir(parents=True)
        (self.dir / "cwd").write_text(f"{self.repo}\n", encoding="utf-8")
        if task is not None:
            (self.dir / "task.md").write_text(task, encoding="utf-8")
        self.hash = candidate_hash(str(self.repo))

    def verdict(self, role: str, *rest: str):  # noqa: ANN201
        return self.box.run("verdict", "demo", role, self.hash, *rest)

    def stored(self, role: str) -> str:
        return (self.dir / "verdicts" / f"{role}.{self.hash}").read_text(encoding="utf-8").strip()

    def inbox(self) -> list[str]:
        inbox = self.dir / "inbox"
        return sorted(p.name for p in inbox.glob("*.md")) if inbox.is_dir() else []

    def briefs(self) -> str:
        proc = self.box.run("review", "demo", "--dry-run")
        assert proc.returncode == EXIT_OK, proc.stderr
        return proc.stdout


def set_profiles(box: Sandbox, profiles: dict[str, dict[str, str]]) -> None:
    config = json.loads(box.config_path.read_text(encoding="utf-8"))
    config["defaults"]["gate_profiles"] = profiles
    box.write_config(config)


@pytest.mark.parametrize("role", ["qa", "review"])
def test_both_gates_get_the_task_path_and_every_criterion(sandbox: Sandbox, role: str) -> None:
    flow = Flow(sandbox, TASK)

    briefs = flow.briefs()
    brief = briefs.split("[Herdr flow] repo=demo rol=")
    mine = next(part for part in brief if part.startswith(role))

    assert "## Spec check (strict)" in mine
    assert str(flow.dir / "task.md") in mine
    assert "1. a valid password opens a session" in mine
    assert "2. a wrong password shows an error and opens no session" in mine
    assert f"herdr-flow verdict demo {role} {flow.hash} --pass --spec-unmet N" in mine


def test_the_spec_section_is_pinned_byte_for_byte(tmp_path: Path) -> None:
    state = FilesystemFlowState(tmp_path, "demo@feat/x")
    state.save_task(TASK)
    repo = {"name": "demo@feat/x", "max_rounds": 2, "path": "/work/demo"}

    brief = build_brief(
        repo,
        "qa",
        1,
        {"focus": "correctness", "spec": "required"},
        "/work/wt",
        "0123456789abcdef",
        state=state,
    )

    assert_prompt_golden("flow_gate_brief_spec.txt", brief.replace(str(tmp_path), "<state>"))


def test_without_the_profile_key_the_brief_is_unchanged(sandbox: Sandbox) -> None:
    set_profiles(sandbox, {"qa": {"focus": "correctness"}, "review": {"focus": "design"}})
    flow = Flow(sandbox, TASK)

    assert "Spec check" not in flow.briefs()


@pytest.mark.parametrize("task", [None, "# Task\n\n## Pasos\n\n- do it\n"])
def test_a_flow_without_task_or_without_criteria_is_exempt(
    sandbox: Sandbox, task: str | None
) -> None:
    flow = Flow(sandbox, task)

    assert "Spec check" not in flow.briefs()


@pytest.mark.parametrize("role", ["qa", "review"])
def test_a_pass_with_unmet_criteria_is_recorded_as_a_fail_with_a_finding(
    sandbox: Sandbox, role: str
) -> None:
    flow = Flow(sandbox, TASK)

    proc = flow.verdict(role, "--pass", "--spec-unmet", "2")

    assert proc.returncode == EXIT_OK
    assert flow.stored(role) == "fail"
    assert "pass -> fail: spec check, 2 acceptance criteria unmet or unverifiable" in proc.stderr
    assert flow.inbox() == [f"{role}-spec-{flow.hash}.md"]
    finding = (flow.dir / "inbox" / f"{role}-spec-{flow.hash}.md").read_text(encoding="utf-8")
    assert "blocker: spec check" in finding
    assert "--spec-unmet 2" in finding


def test_a_fail_with_unmet_criteria_stays_a_fail_and_records_the_finding(sandbox: Sandbox) -> None:
    flow = Flow(sandbox, TASK)

    proc = flow.verdict("qa", "--fail", "--spec-unmet", "1")

    assert proc.returncode == EXIT_OK
    assert flow.stored("qa") == "fail"
    assert flow.inbox() == [f"qa-spec-{flow.hash}.md"]


@pytest.mark.parametrize("extra", [(), ("--spec-unmet", "0")])
def test_zero_unmet_criteria_leave_a_pass_alone(sandbox: Sandbox, extra: tuple[str, ...]) -> None:
    flow = Flow(sandbox, TASK)

    proc = flow.verdict("qa", "--pass", *extra)

    assert proc.returncode == EXIT_OK
    assert flow.stored("qa") == "pass"
    assert flow.inbox() == []


@pytest.mark.parametrize("bad", ["-1", "two"])
def test_spec_unmet_must_be_a_non_negative_integer(sandbox: Sandbox, bad: str) -> None:
    flow = Flow(sandbox, TASK)

    proc = flow.verdict("qa", "--pass", f"--spec-unmet={bad}")

    assert proc.returncode != EXIT_OK
    assert not (flow.dir / "verdicts" / f"qa.{flow.hash}").exists()

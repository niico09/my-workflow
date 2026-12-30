"""Scope check: a gate profile with ``"scope": "warn"`` compares the diff with the task's
``## Touches`` and leaves a minor finding for what falls outside; it never fails a verdict.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from support.sandbox import PACKAGE_COMMAND, Sandbox, default_config

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli._legacy_flow import candidate_hash
from herdr_kit.cli.exit_codes import EXIT_OK
from herdr_kit.flow.domain.events import parse_log

if TYPE_CHECKING:
    from pathlib import Path

# `app.txt` is the uncommitted change every sandbox repo starts with.
TASK = "# Task\n\nDo it.\n\n## Touches\n\n- `mod.py`\n- `app.txt`\n"


def scope_sandbox(tmp_path: Path, profile: dict[str, str]) -> Sandbox:
    box = Sandbox(tmp_path, PACKAGE_COMMAND)
    config = default_config(box.checkout)
    config["defaults"]["gate_profiles"] = {"review": profile}
    box.write_config(config)
    return box


class Flow:
    """One flow, armed with ``task``, whose checkout holds uncommitted ``files``."""

    def __init__(self, box: Sandbox, files: tuple[str, ...], task: str | None = TASK) -> None:
        self.box = box
        self.repo = box.git_repo()
        self.dir = box.flow_dir("demo")
        self.dir.mkdir(parents=True)
        (self.dir / "cwd").write_text(f"{self.repo}\n", encoding="utf-8")
        if task is not None:
            FilesystemFlowState(self.dir.parent, "demo").save_task(task)
        for name in files:
            (self.repo / name).write_text("x = 1\n", encoding="utf-8")
        self.hash = candidate_hash(str(self.repo))

    def stored(self) -> str:
        return (self.dir / "verdicts" / f"review.{self.hash}").read_text(encoding="utf-8").strip()

    def scope_events(self) -> list[tuple[str, str]]:
        text = (self.dir / "events.jsonl").read_text(encoding="utf-8")
        return [(e.actor, e.result) for e in parse_log(text) if e.action == "scope"]

    def inbox(self) -> dict[str, str]:
        return {
            path.name: path.read_text(encoding="utf-8")
            for path in (self.dir / "inbox").glob("*.md")
        }


def test_a_path_outside_the_task_is_a_minor_finding_and_the_pass_stands(tmp_path: Path) -> None:
    box = scope_sandbox(tmp_path, {"scope": "warn"})
    flow = Flow(box, ("mod.py", "extra.py"))

    proc = box.run("verdict", "demo", "review", flow.hash, "--pass")

    assert proc.returncode == EXIT_OK
    assert flow.stored() == "pass"
    assert list(flow.inbox()) == [f"warn-scope-{flow.hash}.md"]
    body = flow.inbox()[f"warn-scope-{flow.hash}.md"]
    assert "minor:" in body
    assert "extra.py" in body
    assert "mod.py" not in body
    assert "extra.py" in proc.stderr
    assert flow.scope_events() == [("review", "issue")]


def test_a_diff_inside_the_task_is_recorded_ok_without_a_finding(tmp_path: Path) -> None:
    box = scope_sandbox(tmp_path, {"scope": "warn"})
    flow = Flow(box, ("mod.py",))

    box.run("verdict", "demo", "review", flow.hash, "--pass")

    assert flow.inbox() == {}
    assert flow.scope_events() == [("review", "ok")]


@pytest.mark.parametrize(
    ("profile", "task"),
    [
        ({"scope": "warn"}, None),
        ({"scope": "warn"}, "# Task\n\nNo declared paths.\n"),
        ({"focus": "design"}, TASK),
    ],
    ids=["no task", "task without touches", "gate not opted in"],
)
def test_flows_that_cannot_or_did_not_opt_in_are_unchanged(
    tmp_path: Path, profile: dict[str, str], task: str | None
) -> None:
    box = scope_sandbox(tmp_path, profile)
    flow = Flow(box, ("mod.py", "extra.py"), task)

    box.run("verdict", "demo", "review", flow.hash, "--pass")

    assert flow.stored() == "pass"
    assert flow.inbox() == {}
    assert flow.scope_events() == []


def test_a_diff_that_moved_since_the_review_is_not_judged(tmp_path: Path) -> None:
    box = scope_sandbox(tmp_path, {"scope": "warn"})
    flow = Flow(box, ("mod.py", "extra.py"))
    (flow.repo / "later.py").write_text("y = 2\n", encoding="utf-8")

    box.run("verdict", "demo", "review", flow.hash, "--pass")

    assert flow.inbox() == {}
    assert flow.scope_events() == []


def test_it_works_next_to_the_tests_warning_of_the_same_gate(tmp_path: Path) -> None:
    box = scope_sandbox(tmp_path, {"scope": "warn", "tests": "warn"})
    flow = Flow(box, ("mod.py", "extra.py"))

    box.run("verdict", "demo", "review", flow.hash, "--pass")

    assert sorted(flow.inbox()) == [
        f"warn-scope-{flow.hash}.md",
        f"warn-untested-{flow.hash}.md",
    ]

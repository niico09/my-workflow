"""RunStack: a QA harness worktree, the stack up against the integration, always down."""

from __future__ import annotations

from typing import Any

from support.verification_fakes import FakeEvidence, FakeGitWorkspace, FakeQaStack

from herdr_kit.verification.application.ports import PortsBusyError, StackError
from herdr_kit.verification.application.stack import RunStack
from herdr_kit.verification.domain.integration import (
    DevRepo,
    IntegrationOutcome,
    MergedTask,
    RepoResult,
)
from herdr_kit.verification.domain.stack import QaTarget, StackStatus

RUN_DIR = "/w/Acme/.herdr/runs/r1"
BE = DevRepo("acme-be", "/w/Acme-be", "main", side="back")
FE = DevRepo("acme-fe", "/w/Acme-fe", "main", side="front", e2e=True)
QA = QaTarget("qa-lab", "/w/qa-lab", "acme", "scripts/client-up.sh", "agents/qa-tester.md")
INTEGRATED = IntegrationOutcome(
    (
        RepoResult(
            "acme-be",
            f"{RUN_DIR}/integ/acme-be",
            "main",
            "integ/r1",
            (MergedTask("t1", "api", None, "api"),),
            "a1",
        ),
        RepoResult("acme-fe", f"{RUN_DIR}/integ/acme-fe", "main", None, (), "b2"),
    )
)

RUN: dict[str, Any] = {
    "repos": (BE, FE),
    "integration": INTEGRATED,
    "run_dir": RUN_DIR,
    "project": "herdr-r1",
}


def make(stack: FakeQaStack) -> tuple[RunStack, FakeGitWorkspace, FakeEvidence]:
    git, evidence = FakeGitWorkspace(), FakeEvidence()
    evidence.existing.add(f"{RUN_DIR}/qa/reports/logs")
    return RunStack(git, stack, timeout_s=600.0), git, evidence


def test_the_stack_runs_from_a_harness_worktree_pointed_at_the_integration() -> None:
    stack = FakeQaStack()
    use_case, git, evidence = make(stack)

    session = use_case.up(QA, evidence=evidence, **RUN)
    notes = use_case.down(session, evidence, keep=False)

    assert session.outcome.status is StackStatus.UP
    assert session.outcome.log == "stack/client-up.log"
    [request] = stack.requests
    assert request.harness_dir == f"{RUN_DIR}/qa"
    assert request.locals == {"be": f"{RUN_DIR}/integ/acme-be", "fe": f"{RUN_DIR}/integ/acme-fe"}
    assert (request.client, request.up_script, request.project) == (
        "acme",
        "scripts/client-up.sh",
        "herdr-r1",
    )
    assert request.log_file == "/evidence/stack/client-up.log"
    assert stack.calls == ["prepare", "start", "stop"]
    assert ("add", f"{RUN_DIR}/qa", "HEAD", "-") in git.ops
    assert git.ops[-1] == ("discard", f"{RUN_DIR}/qa", "-")
    assert "stack/logs" in evidence.kept
    assert notes == []


def test_without_a_qa_harness_the_stack_is_skipped_with_a_note() -> None:
    stack = FakeQaStack()
    use_case, git, evidence = make(stack)

    session = use_case.up(None, evidence=evidence, **RUN)
    use_case.down(session, evidence, keep=False)

    assert session.outcome.status is StackStatus.SKIPPED
    assert "no QA harness" in session.outcome.detail
    assert stack.calls == []
    assert git.ops == []


def test_busy_ports_fail_the_stack_before_anything_starts() -> None:
    stack = FakeQaStack(prepare_error=PortsBusyError((4000, 9099)))
    use_case, _, evidence = make(stack)

    session = use_case.up(QA, evidence=evidence, **RUN)
    use_case.down(session, evidence, keep=False)

    assert session.outcome.status is StackStatus.FAILED
    assert "4000, 9099" in session.outcome.detail
    assert stack.calls == ["prepare", "stop"]


def test_a_failed_start_is_still_torn_down_and_teardown_problems_are_notes() -> None:
    stack = FakeQaStack(start_error=StackError("client-up exited 1"), stop_notes=["kill 42"])
    use_case, git, evidence = make(stack)

    session = use_case.up(QA, evidence=evidence, **RUN)
    notes = use_case.down(session, evidence, keep=True)

    assert session.outcome.status is StackStatus.FAILED
    assert session.outcome.detail == "client-up exited 1"
    assert stack.calls == ["prepare", "start", "stop"]
    assert notes == ["kill 42"]
    assert git.ops[-1][0] == "add"  # --keep-integ keeps the harness worktree


def test_a_harness_worktree_that_cannot_be_added_fails_the_stack() -> None:
    class Broken(FakeGitWorkspace):
        def add_worktree(self, checkout: str, path: str, start: str, branch: str | None) -> None:
            from herdr_kit.verification.application.ports import (  # noqa: PLC0415
                GitWorkspaceError,
            )

            raise GitWorkspaceError("not a git repository")

    stack = FakeQaStack()
    use_case = RunStack(Broken(), stack, timeout_s=1.0)

    session = use_case.up(QA, evidence=FakeEvidence(), **RUN)

    assert session.outcome.status is StackStatus.FAILED
    assert "not a git repository" in session.outcome.detail
    assert stack.calls == []

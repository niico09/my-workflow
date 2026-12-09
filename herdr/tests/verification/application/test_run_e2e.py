"""RunE2e: brief by the planner, test drafted by pi (no app, no secrets), verdict by a
deterministic run, and at most one repair round fed a redacted failure log."""

from __future__ import annotations

from datetime import UTC, datetime

from support.harness import builtin_harness
from support.planning_fakes import ScriptedRunner
from support.planning_fixtures import plan, task
from support.verification_fakes import FakeAnalyzer, FakeE2eExecutor, FakeEvidence, FakeInspector

from herdr_kit.orchestration.domain.run import RunId, RunState
from herdr_kit.shared.ports.agent_runner import (
    AgentRunnerError,
    AgentSandboxUnavailable,
    ToolPolicy,
)
from herdr_kit.verification.application.e2e import E2eDraft, RunE2e
from herdr_kit.verification.application.guard import GuardE2eTest
from herdr_kit.verification.application.ports import E2eRunError, GuardError
from herdr_kit.verification.domain.e2e import E2eVerdict
from herdr_kit.verification.domain.guard import (
    DRAFT,
    REPAIR,
    ChangeKind,
    GuardFinding,
    GuardVerdict,
    PathEntry,
)

NOW = datetime(2026, 11, 27, 2, 15, 9, tzinfo=UTC)
STATE = RunState.start(RunId.new(NOW, "Agregar favoritos"), "/w", "Agregar favoritos", None, NOW)
FRONT = "/run/integ/acme-fe"
TEST = "tests/agregar-favoritos.e2e.ts"
OUTPUT = ".e2e/herdr-agregar-favoritos"
SECRET = "pk_live_0123456789"  # noqa: S105 (a fake secret)
PLAN = plan(
    task("api", "acme-be", branch="acme-1-api"),
    task("screen", "acme-fe", branch="acme-1-screen", depends_on=("api",)),
    contract="POST /favorites -> 201",
)


def make(
    brief: list[str | AgentRunnerError],
    agent: list[str | AgentRunnerError],
    *,
    writes_test: bool = True,
    exit_code: int = 0,
    guard: tuple[FakeInspector, FakeAnalyzer] | None = None,
) -> tuple[RunE2e, ScriptedRunner, ScriptedRunner, FakeE2eExecutor, FakeEvidence]:
    planner, pi = ScriptedRunner(brief, "claude"), ScriptedRunner(agent, "pi", path_denies=False)
    executor, evidence = FakeE2eExecutor(exit_code=exit_code), FakeEvidence()
    if writes_test:
        evidence.existing.add(f"{FRONT}/{TEST}")
    evidence.existing.add(f"{FRONT}/{OUTPUT}")
    inspector, analyzer = guard or (FakeInspector(), FakeAnalyzer())
    use_case = RunE2e(
        planner,
        pi,
        executor,
        guard=GuardE2eTest(inspector, analyzer),
        timeout_s=1200.0,
        harness=builtin_harness(),
    )
    return use_case, planner, pi, executor, evidence


def draft(use_case: RunE2e, evidence: FakeEvidence, front: str | None = FRONT) -> E2eDraft:
    return use_case.draft(
        PLAN, STATE, front_worktree=front, qa_contract="Evidence first.", evidence=evidence
    )


def test_the_agent_drafts_the_test_without_app_and_the_run_judges_it() -> None:
    use_case, planner, pi, executor, evidence = make(["# Brief\nFavoritos"], ["all written"])

    written = draft(use_case, evidence)
    outcome = use_case.judge(written, evidence)

    assert written.blocked is None
    assert outcome.verdict is E2eVerdict.PASSED
    assert outcome.exit_code == 0
    assert outcome.test_file == TEST
    assert outcome.repaired is False
    [brief_request] = planner.requests
    assert brief_request.tools is ToolPolicy.NONE
    for text in ("Agregar favoritos", "POST /favorites -> 201", "screen works", "Evidence first."):
        assert text in brief_request.prompt
    [agent_request] = pi.requests
    assert agent_request.tools is ToolPolicy.FULL
    assert agent_request.cwd == FRONT
    assert TEST in agent_request.prompt
    assert "# Brief\nFavoritos" in agent_request.prompt
    assert "cannot run the app" in agent_request.prompt
    assert "typecheck" in agent_request.prompt
    assert executor.runs == [(FRONT, TEST, OUTPUT, 1200.0)]
    assert set(evidence.kept) >= {
        "e2e/brief.md",
        "e2e/agent.md",
        "e2e/agregar-favoritos.e2e.ts",
        "e2e/output",
    }


def test_the_verdict_is_the_exit_code_not_the_agents_claim() -> None:
    use_case, *_, evidence = make(["brief"], ["PASSED, everything works"], exit_code=1)

    outcome = use_case.judge(draft(use_case, evidence), evidence)

    assert outcome.verdict is E2eVerdict.FAILED
    assert outcome.exit_code == 1


def test_an_agent_failure_still_judges_the_test_it_left() -> None:
    use_case, *_, executor, evidence = make(["brief"], [AgentRunnerError("pi: timed out")])

    written = draft(use_case, evidence)
    outcome = use_case.judge(written, evidence)

    assert outcome.verdict is E2eVerdict.PASSED
    assert outcome.agent_note == "pi: timed out"
    assert len(executor.runs) == 1


def test_an_unavailable_sandbox_blocks_the_step_even_with_a_test_file() -> None:
    use_case, *_, evidence = make(
        ["brief"], [AgentSandboxUnavailable("pi: sandbox unavailable (no bwrap)")]
    )

    written = draft(use_case, evidence)

    assert written.blocked is not None
    assert written.blocked.verdict is E2eVerdict.FAILED
    assert "sandbox unavailable" in written.blocked.detail


def test_no_test_file_blocks_the_step() -> None:
    use_case, *_, evidence = make(["brief"], ["done"], writes_test=False)

    written = draft(use_case, evidence)

    assert written.blocked is not None
    assert written.blocked.verdict is E2eVerdict.FAILED
    assert TEST in written.blocked.detail


def test_a_brief_failure_blocks_the_step() -> None:
    use_case, _, pi, _, evidence = make([AgentRunnerError("claude: overloaded")], ["x"])

    written = draft(use_case, evidence)

    assert written.blocked is not None
    assert "overloaded" in written.blocked.detail
    assert pi.requests == []


def test_a_runner_that_cannot_run_fails_without_exit_code() -> None:
    use_case, *_, executor, evidence = make(["brief"], ["done"])
    executor.error = E2eRunError("timed out after 1200s")

    outcome = use_case.judge(draft(use_case, evidence), evidence)

    assert outcome.verdict is E2eVerdict.FAILED
    assert outcome.exit_code is None
    assert "timed out" in outcome.detail


def test_a_front_that_cannot_run_the_e2e_fails_before_any_agent_runs() -> None:
    use_case, planner, pi, executor, evidence = make(["brief"], ["done"])
    executor.command_error = E2eRunError("no package.json script runs `e2e run`")

    written = draft(use_case, evidence)

    assert written.blocked is not None
    assert written.blocked.verdict is E2eVerdict.FAILED
    assert "no package.json script runs `e2e run`" in written.blocked.detail
    assert planner.requests == []
    assert pi.requests == []
    assert use_case.judge(written, evidence) is written.blocked
    assert executor.runs == []


def test_without_a_front_the_step_is_skipped() -> None:
    use_case, planner, *_, evidence = make(["brief"], ["done"])

    written = draft(use_case, evidence, front=None)

    assert written.blocked is not None
    assert written.blocked.verdict is E2eVerdict.SKIPPED
    assert planner.requests == []


def test_the_repair_round_gets_a_redacted_log_and_writes_its_own_evidence() -> None:
    use_case, _, pi, executor, evidence = make(["brief"], ["drafted", "fixed selectors"])
    written = draft(use_case, evidence)
    failed = use_case.judge(written, evidence)
    evidence.kept["e2e/run.log"] = f"login failed with key {SECRET}\nselector #fav not found\n"

    repaired = use_case.repair(written, failed, evidence, redact=lambda t: t.replace(SECRET, "***"))
    outcome = use_case.judge(repaired, evidence)

    repair_request = pi.requests[1]
    assert repair_request.tools is ToolPolicy.FULL
    assert repair_request.cwd == FRONT
    assert SECRET not in repair_request.prompt
    assert "login failed with key ***" in repair_request.prompt
    assert "selector #fav not found" in repair_request.prompt
    assert "do not weaken" in repair_request.prompt.lower()
    assert TEST in repair_request.prompt
    assert outcome.repaired is True
    assert len(executor.runs) == 2
    assert {"e2e/repair/agent.md", "e2e/repair/agregar-favoritos.e2e.ts"} <= set(evidence.kept)
    assert "e2e/repair/output" in evidence.kept


def test_a_failed_repair_agent_is_a_note_and_the_test_is_judged_again() -> None:
    use_case, *_, evidence = make(["brief"], ["drafted", AgentRunnerError("pi: quota")])
    written = draft(use_case, evidence)
    failed = use_case.judge(written, evidence)

    repaired = use_case.repair(written, failed, evidence, redact=lambda t: t)

    assert repaired.agent_note == "repair: pi: quota"
    assert repaired.blocked is None


EVAL = GuardFinding("eval", TEST, 3, "eval(x)")


def test_a_passing_guard_lets_the_test_be_judged_and_is_on_the_outcome() -> None:
    inspector = FakeInspector((PathEntry(TEST, ChangeKind.UNTRACKED, "d1"),))
    use_case, *_, executor, evidence = make(["brief"], ["done"], guard=(inspector, FakeAnalyzer()))

    outcome = use_case.judge(draft(use_case, evidence), evidence)

    assert inspector.calls == ["snapshot", "snapshot"]  # before and after the agent
    assert [(g.round, g.verdict) for g in outcome.guards] == [(DRAFT, GuardVerdict.PASSED)]
    assert not outcome.guard_rejected
    assert len(executor.runs) == 1


def test_a_rejected_draft_is_blocked_and_never_run() -> None:
    analyzer = FakeAnalyzer([(EVAL,)])
    use_case, *_, executor, evidence = make(["brief"], ["done"], guard=(FakeInspector(), analyzer))

    written = draft(use_case, evidence)
    outcome = use_case.judge(written, evidence)

    assert written.blocked is outcome
    assert outcome.verdict is E2eVerdict.FAILED
    assert outcome.guard_rejected
    assert outcome.exit_code is None
    assert "guard rejected" in outcome.detail
    assert outcome.guards[0].findings == (EVAL,)
    assert executor.runs == []
    assert "e2e/agregar-favoritos.e2e.ts" in evidence.kept  # what the agent wrote, kept


def test_a_guard_that_cannot_snapshot_blocks_before_the_agent_runs() -> None:
    inspector = FakeInspector(error=GuardError("not an integration worktree"))
    use_case, _, pi, _, evidence = make(["brief"], ["done"], guard=(inspector, FakeAnalyzer()))

    written = draft(use_case, evidence)

    assert written.blocked is not None
    assert written.blocked.guard_rejected
    assert pi.requests == []


def test_a_rejected_repair_is_blocked_with_both_rounds_on_the_outcome() -> None:
    analyzer = FakeAnalyzer([(), (EVAL,)])
    use_case, *_, executor, evidence = make(
        ["brief"], ["drafted", "fixed"], exit_code=1, guard=(FakeInspector(), analyzer)
    )
    written = draft(use_case, evidence)
    failed = use_case.judge(written, evidence)

    repaired = use_case.repair(written, failed, evidence, redact=lambda t: t)

    assert repaired.blocked is not None
    assert repaired.blocked.repaired
    rounds = [(g.round, g.verdict) for g in repaired.blocked.guards]
    assert rounds == [(DRAFT, GuardVerdict.PASSED), (REPAIR, GuardVerdict.REJECTED)]
    assert use_case.judge(repaired, evidence) is repaired.blocked
    assert len(executor.runs) == 1


def test_both_prompts_state_the_guard_rules() -> None:
    use_case, _, pi, _, evidence = make(["brief"], ["drafted", "fixed"], exit_code=1)
    written = draft(use_case, evidence)
    use_case.repair(written, use_case.judge(written, evidence), evidence, redact=lambda t: t)

    for request in pi.requests:
        prompt = request.prompt
        assert f"Only `{TEST}` may change" in prompt
        assert "`e2e`, `@e2e-dev/*`" in prompt
        assert "process" in prompt
        assert "rejected" in prompt


def test_the_draft_prompt_asks_for_screenshots_that_show_the_change() -> None:
    use_case, _, pi, _, evidence = make(["brief"], ["drafted"], exit_code=0)
    draft(use_case, evidence)

    prompt = pi.requests[0].prompt
    assert "only the visible viewport" in prompt
    assert "scroll" in prompt


def test_the_draft_prompt_warns_that_screenshots_stop_after_a_credential_fill() -> None:
    use_case, _, pi, _, evidence = make(["brief"], ["drafted"], exit_code=0)
    draft(use_case, evidence)

    prompt = pi.requests[0].prompt
    assert "after a credential is filled" in prompt
    assert "rest of that test" in prompt

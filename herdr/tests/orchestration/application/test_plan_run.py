"""PlanRun and ResumeRun: a run is created, planned, persisted and resumable."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from support.harness import builtin_harness
from support.orchestration_fakes import (
    FakeFlowGateway,
    FakeNotifier,
    InMemoryRunStore,
    ManualClock,
    ScriptedRunners,
    TickingClock,
    pr,
)
from support.planning_fakes import VALID_ANSWER, FakeParentContext
from support.planning_fixtures import PARENT_DIR, flow_document

from herdr_kit.flow.domain.config import FlowConfig
from herdr_kit.orchestration.application.dispatch_run import DispatchRun, DispatchSettings
from herdr_kit.orchestration.application.plan_run import PlanRun, RunPlanningError
from herdr_kit.orchestration.application.resume import (
    NothingToResumeError,
    ResumeRun,
    default_handlers,
)
from herdr_kit.orchestration.domain.run import RunEvent, RunId, RunPhase, RunState
from herdr_kit.planning.application.plan_task import (
    ManifestMissingError,
    PlanRejectedError,
    PlanTask,
)
from herdr_kit.shared.ports.agent_runner import AgentQuotaExceeded, AgentRunnerError, AgentUsage


def make(
    runners: ScriptedRunners,
    *,
    notifier: FakeNotifier | None = None,
    context: FakeParentContext | None = None,
) -> tuple[PlanRun, InMemoryRunStore, FakeNotifier]:
    store, notes = InMemoryRunStore(), notifier or FakeNotifier()
    config = FlowConfig.from_document(flow_document(), "flow.json")
    planner = PlanTask(context or FakeParentContext(), config, PARENT_DIR, builtin_harness())
    return (
        PlanRun(store, planner, runners, notes, TickingClock(), parent_dir=PARENT_DIR),
        store,
        notes,
    )


def test_start_creates_plans_and_persists_the_run() -> None:
    use_case, store, _ = make(ScriptedRunners(claude=[VALID_ANSWER]))

    state = use_case.start("Agregar favoritos", ticket="ACME-7", explore=False)

    assert state.phase is RunPhase.PLANNED
    assert state.backend == "claude"
    assert state.plan_file == "plan.json"
    assert state.ticket == "ACME-7"
    assert store.load(state.run_id) == state
    assert {t.branch for t in store.plans[state.run_id].tasks} == {"acme-7-api", "acme-7-screen"}
    assert store.kinds(state.run_id) == ["created", "agent_call", "plan_attempts", "transition"]
    assert store.events(state.run_id)[-1].detail == {"from": "planning", "to": "planned"}


def entries(store: InMemoryRunStore, run_id: RunId, kind: str) -> list[dict[str, str]]:
    return [dict(e.detail) for e in store.events(run_id) if e.kind == kind]


def test_a_plan_valid_at_the_first_answer_is_journaled_as_not_repaired() -> None:
    use_case, store, _ = make(ScriptedRunners(claude=[VALID_ANSWER]))

    state = use_case.start("x", ticket=None, explore=False)

    assert entries(store, state.run_id, "plan_attempts") == [
        {"attempts": "1", "backend": "claude", "repaired": "no"}
    ]


def test_a_plan_that_needed_the_repair_round_is_journaled_as_repaired() -> None:
    use_case, store, _ = make(ScriptedRunners(claude=['{"scope": "x", "tasks": []}', VALID_ANSWER]))

    state = use_case.start("x", ticket=None, explore=False)

    assert entries(store, state.run_id, "plan_attempts") == [
        {"attempts": "2", "backend": "claude", "repaired": "yes"}
    ]
    assert len(entries(store, state.run_id, "agent_call")) == 2


def test_every_planner_call_journals_the_usage_the_backend_reported() -> None:
    runners = ScriptedRunners(claude=[VALID_ANSWER])
    runners.primary.model = "opus"
    runners.primary.usage = AgentUsage(1200, 340, 0.31)
    use_case, store, _ = make(runners)

    state = use_case.start("x", ticket=None, explore=False)

    assert entries(store, state.run_id, "agent_call") == [
        {
            "role": "planner",
            "backend": "claude",
            "harness": str(builtin_harness().id),
            "model": "opus",
            "input_tokens": "1200",
            "output_tokens": "340",
            "cost_usd": "0.31",
        }
    ]


def test_a_backend_that_reports_no_usage_leaves_the_fields_out() -> None:
    use_case, store, _ = make(ScriptedRunners(claude=[VALID_ANSWER]))

    state = use_case.start("x", ticket=None, explore=False)

    assert entries(store, state.run_id, "agent_call") == [
        {"role": "planner", "backend": "claude", "harness": str(builtin_harness().id)}
    ]


def test_a_missing_manifest_fails_before_any_run_exists() -> None:
    use_case, store, _ = make(ScriptedRunners(), context=FakeParentContext(manifest=None))

    with pytest.raises(ManifestMissingError):
        use_case.start("x", ticket=None, explore=False)

    assert store.states == {}


def test_a_rejected_plan_leaves_the_run_planning_with_the_error() -> None:
    bad = '{"scope": "x", "tasks": []}'
    use_case, store, _ = make(ScriptedRunners(claude=[bad, bad]))

    with pytest.raises(RunPlanningError) as caught:
        use_case.start("x", ticket=None, explore=False)

    assert isinstance(caught.value.__cause__, PlanRejectedError)
    state = store.load(caught.value.run_id)
    assert state.phase is RunPhase.PLANNING
    assert state.error is not None
    assert "no tasks" in state.error
    assert store.kinds(state.run_id) == ["created", "agent_call", "agent_call", "planning_failed"]
    assert store.events(state.run_id)[-1].detail["attempts"] == "2"


def test_a_quota_switch_is_persisted_journaled_and_notified() -> None:
    runners = ScriptedRunners(claude=[AgentQuotaExceeded("claude: usage limit")], pi=[VALID_ANSWER])
    use_case, store, notifier = make(runners)

    state = use_case.start("x", ticket=None, explore=False)

    assert state.backend == "pi"
    assert state.fallback_activated_at is not None
    assert store.kinds(state.run_id) == [
        "created",
        "backend_switch",
        "agent_call",
        "plan_attempts",
        "transition",
    ]
    switch = store.events(state.run_id)[1]
    assert switch.detail["from"] == "claude"
    assert switch.detail["to"] == "pi"
    assert len(notifier.sent) == 1
    assert "pi" in notifier.sent[0][1]


def test_a_notifier_failure_never_fails_the_run(caplog: pytest.LogCaptureFixture) -> None:
    runners = ScriptedRunners(claude=[AgentQuotaExceeded("claude: limit")], pi=[VALID_ANSWER])
    use_case, _, _ = make(runners, notifier=FakeNotifier(broken=True))

    assert use_case.start("x", ticket=None, explore=False).phase is RunPhase.PLANNED
    assert "herdr is not running" in caplog.text


def test_resume_replans_an_interrupted_run_on_the_backend_it_fell_back_to() -> None:
    runners = ScriptedRunners(
        claude=[AgentQuotaExceeded("claude: limit")], pi=[AgentRunnerError("pi: crashed")]
    )
    use_case, store, _ = make(runners)
    with pytest.raises(RunPlanningError) as caught:
        use_case.start("x", ticket=None, explore=False)
    runners.pi.append(VALID_ANSWER)

    outcome = ResumeRun(
        store, default_handlers(use_case, lambda: dispatcher(store), FakeVerifier)
    ).resume(caught.value.run_id)

    assert outcome.state.phase is RunPhase.PLANNED
    assert outcome.state.error is None
    assert runners.built_switched == [False, True]
    assert len(runners.primary.requests) == 1  # only the first attempt reached claude


def dispatcher(store: InMemoryRunStore) -> DispatchRun:
    flows = FakeFlowGateway(polls={"acme-be@api": [pr("u1")], "acme-fe@screen": [pr("u2")]})
    return DispatchRun(
        store, flows, FakeNotifier(), TickingClock(), ManualClock(), settings=DispatchSettings()
    )


@dataclass
class FakeVerifier:
    """Ends every run it is given DONE (or FAILED with ``error``)."""

    error: str | None = None
    verified: list[RunPhase] = field(default_factory=list[RunPhase])

    def run(self, state: RunState) -> RunState:
        self.verified.append(state.phase)
        now = datetime.now(UTC)
        if self.error:
            return state.with_error(self.error, now).advance(RunEvent.FAILED, now)
        return state.advance(RunEvent.INTEGRATED, now).advance(RunEvent.VERIFIED, now)


def test_resume_of_a_planned_run_dispatches_and_verifies_it() -> None:
    use_case, store, _ = make(ScriptedRunners(claude=[VALID_ANSWER]))
    state = use_case.start("x", ticket=None, explore=False)
    verifier = FakeVerifier()

    handlers = default_handlers(use_case, lambda: dispatcher(store), lambda: verifier)
    outcome = ResumeRun(store, handlers).resume(state.run_id)

    assert outcome.state.phase is RunPhase.DONE
    assert verifier.verified == [RunPhase.INTEGRATING]
    assert outcome.message == f"run {state.run_id} done"


@pytest.mark.parametrize("phase", [RunPhase.INTEGRATING, RunPhase.VERIFYING])
def test_resume_of_an_integrating_or_verifying_run_verifies_it(phase: RunPhase) -> None:
    use_case, store, _ = make(ScriptedRunners(claude=[VALID_ANSWER]))
    state = use_case.start("x", ticket=None, explore=False)
    integrating = dispatcher(store).run(state)
    if phase is RunPhase.VERIFYING:
        store.save(integrating.advance(RunEvent.INTEGRATED, datetime.now(UTC)))
    verifier = FakeVerifier(error="verification failed: E2E failed")

    handlers = default_handlers(use_case, lambda: dispatcher(store), lambda: verifier)
    outcome = ResumeRun(store, handlers).resume(state.run_id)

    assert verifier.verified == [phase]
    assert outcome.state.phase is RunPhase.FAILED
    assert outcome.message == f"run {state.run_id} failed: verification failed: E2E failed"


def test_resume_of_a_phase_without_handler_is_refused() -> None:
    use_case, store, _ = make(ScriptedRunners(claude=[VALID_ANSWER]))
    state = use_case.start("x", ticket=None, explore=False)
    store.save(state.advance(RunEvent.CANCELLED, datetime.now(UTC)))

    with pytest.raises(NothingToResumeError, match="cancelled"):
        ResumeRun(
            store, default_handlers(use_case, lambda: dispatcher(store), FakeVerifier)
        ).resume(state.run_id)


def test_replanning_a_run_that_is_not_planning_is_refused() -> None:
    use_case, _, _ = make(ScriptedRunners(claude=[VALID_ANSWER]))
    state = use_case.start("x", ticket=None, explore=False)

    with pytest.raises(ValueError, match="planned"):
        use_case.replan(state)

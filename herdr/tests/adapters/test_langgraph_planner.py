"""Opt-in LangGraph planning engine: SQLite checkpoints, resume, redaction, and traces."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from support.harness import builtin_harness
from support.planning_fakes import (
    VALID_ANSWER,
    FakeParentContext,
    ScriptedRunner,
    answer_json,
    answer_task,
)
from support.planning_fixtures import PARENT_DIR, flow_document

from herdr_kit.adapters.langgraph_planner import (
    LangGraphPlanner,
    list_plan_threads,
    prune_plan_threads,
    stable_thread_id,
)
from herdr_kit.flow.domain.config import FlowConfig
from herdr_kit.planning.application.plan_task import (
    PlanRejectedError,
    PlanRequest,
    PlanTask,
)
from herdr_kit.shared.ports.agent_runner import AgentRequest, AgentResult, AgentRunnerError

if TYPE_CHECKING:
    from pathlib import Path

REQUEST = PlanRequest(task="Agregar favoritos de propiedades")


def _base_planner() -> PlanTask:
    config = FlowConfig.from_document(flow_document("ACME"), "flow.json")
    return PlanTask(FakeParentContext(), config, PARENT_DIR, builtin_harness())


def test_langgraph_planner_happy_path_and_sqlite_checkpoint(tmp_path: Path) -> None:
    db_path = tmp_path / "checkpoints.sqlite"
    runner = ScriptedRunner([VALID_ANSWER])
    exporter = InMemorySpanExporter()
    lg = LangGraphPlanner(
        _base_planner(),
        environ={},
        exporter=exporter,
        checkpoint_db=db_path,
    )

    outcome = lg.plan(REQUEST, runner)

    assert [t.id for t in outcome.plan.tasks] == ["api", "screen"]
    assert outcome.attempts == 1
    assert outcome.backend == "claude"
    assert lg.last_steps == ("invoke_agent", "validate_plan")
    assert lg.last_thread_id == stable_thread_id(REQUEST.task)
    assert lg.last_checkpoint_values is not None
    assert lg.last_checkpoint_values["status"] == "valid"
    assert db_path.exists()
    assert exporter.get_finished_spans() == ()


def test_langgraph_planner_repairs_invalid_plan_and_exports_trace_with_key(tmp_path: Path) -> None:
    db_path = tmp_path / "checkpoints.sqlite"
    cyclic = answer_json(answer_task("a", depends_on=("b",)), answer_task("b", depends_on=("a",)))
    runner = ScriptedRunner([cyclic, VALID_ANSWER])
    exporter = InMemorySpanExporter()
    lg = LangGraphPlanner(
        _base_planner(),
        environ={"LANGSMITH_API_KEY": "lsv2_test_plan_key_12345"},
        exporter=exporter,
        checkpoint_db=db_path,
    )

    outcome = lg.plan(REQUEST, runner)

    assert outcome.attempts == 2
    assert lg.last_steps == (
        "invoke_agent",
        "validate_plan",
        "build_repair",
        "invoke_agent",
        "validate_plan",
    )
    spans = exporter.get_finished_spans()
    names = [s.name for s in spans]
    assert "herdr.plan.langgraph" in names
    assert names.count("herdr.plan.langgraph.invoke_agent") == 2
    assert names.count("herdr.plan.langgraph.validate_plan") == 2
    assert names.count("herdr.plan.langgraph.build_repair") == 1


def test_langgraph_planner_rejects_after_max_attempts(tmp_path: Path) -> None:
    db_path = tmp_path / "checkpoints.sqlite"
    bad = answer_json(answer_task("a", "qa-lab"))
    runner = ScriptedRunner([bad, bad])
    lg = LangGraphPlanner(_base_planner(), environ={}, checkpoint_db=db_path)

    with pytest.raises(PlanRejectedError):
        lg.plan(REQUEST, runner)

    assert lg.last_steps == (
        "invoke_agent",
        "validate_plan",
        "build_repair",
        "invoke_agent",
        "validate_plan",
    )


def test_langgraph_resume_from_sqlite_skips_completed_nodes(tmp_path: Path) -> None:
    """Simulate a crash on attempt 2 after attempt 1 + build_repair were checkpointed.

    Resuming on a fresh LangGraphPlanner instance must NOT repeat attempt 1.
    """
    db_path = tmp_path / "checkpoints.sqlite"
    cyclic = answer_json(answer_task("a", depends_on=("b",)), answer_task("b", depends_on=("a",)))
    tid = "plan-resume-test-1"

    class _CrashOnSecondCall:
        backend = "claude"
        supports_path_denies = True

        def __init__(self) -> None:
            self.calls = 0

        def run(self, request: AgentRequest) -> AgentResult:
            self.calls += 1
            if self.calls == 1:
                return AgentResult(cyclic, "claude")
            raise AgentRunnerError("simulated crash before attempt 2")

    first_runner = _CrashOnSecondCall()
    lg1 = LangGraphPlanner(
        _base_planner(),
        environ={},
        checkpoint_db=db_path,
        thread_id=tid,
        resume=False,
    )
    with pytest.raises(AgentRunnerError, match="simulated crash"):
        lg1.plan(REQUEST, first_runner)
    assert first_runner.calls == 2  # attempt 1 returned cyclic, attempt 2 crashed

    # Now resume in a brand-new planner instance with a runner that only answers once!
    resume_runner = ScriptedRunner([VALID_ANSWER])
    lg2 = LangGraphPlanner(
        _base_planner(),
        environ={},
        checkpoint_db=db_path,
        thread_id=tid,
        resume=True,
    )
    outcome = lg2.plan(REQUEST, resume_runner)

    # Attempt 1 and build_repair were NOT repeated: only the interrupted attempt 2 ran
    assert len(resume_runner.requests) == 1
    assert outcome.attempts == 2
    assert lg2.last_steps == (
        "invoke_agent",
        "validate_plan",
        "build_repair",
        "invoke_agent",
        "validate_plan",
    )


def test_sqlite_checkpoint_redacts_secrets_and_supports_list_and_prune(tmp_path: Path) -> None:
    db_path = tmp_path / "checkpoints.sqlite"
    gh_val = "ghp_never_persist_this_in_sqlite_999"
    req = PlanRequest(task=f"Use {gh_val} in task")
    runner = ScriptedRunner([VALID_ANSWER])

    lg = LangGraphPlanner(
        _base_planner(),
        environ={"GITHUB_TOKEN": gh_val},
        checkpoint_db=db_path,
        thread_id="thread-a",
    )
    lg.plan(req, runner)

    # Raw SQLite file must NOT contain the secret anywhere
    raw_bytes = db_path.read_bytes()
    assert gh_val.encode("utf-8") not in raw_bytes

    # Add a second thread, then list & prune
    lg_b = LangGraphPlanner(
        _base_planner(),
        environ={},
        checkpoint_db=db_path,
        thread_id="thread-b",
    )
    lg_b.plan(REQUEST, ScriptedRunner([VALID_ANSWER]))

    threads = list_plan_threads(db_path)
    assert [t.thread_id for t in threads] == ["thread-a", "thread-b"]
    assert all(t.status == "valid" for t in threads)

    deleted = prune_plan_threads(db_path, keep_latest=1)
    assert deleted == 1
    remaining = list_plan_threads(db_path)
    assert len(remaining) == 1

    # Verify DB stays readable and valid SQLite
    conn = sqlite3.connect(str(db_path))
    try:
        count = conn.execute("SELECT COUNT(DISTINCT thread_id) FROM checkpoints").fetchone()[0]
        assert count == 1
    finally:
        conn.close()

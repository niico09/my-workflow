"""The planner's prompts, byte for byte (see support/prompt_golden.py)."""

from __future__ import annotations

import pytest
from support.harness import builtin_harness
from support.planning_fakes import VALID_ANSWER, FakeParentContext, ScriptedRunner, answer_json
from support.planning_fakes import answer_task as task
from support.planning_fixtures import PARENT_DIR, flow_document
from support.prompt_golden import assert_prompt_golden

from herdr_kit.flow.domain.config import FlowConfig
from herdr_kit.planning.application.plan_task import PlanRequest, PlanTask


def planner(prefix: str | None) -> PlanTask:
    config = FlowConfig.from_document(flow_document(prefix), "flow.json")
    return PlanTask(FakeParentContext(), config, PARENT_DIR, builtin_harness())


@pytest.mark.parametrize(("prefix", "explore"), [("ACME", False), (None, True)])
def test_planning_prompt(prefix: str | None, explore: bool) -> None:
    runner = ScriptedRunner([VALID_ANSWER])

    planner(prefix).plan(PlanRequest(task="Agregar favoritos", explore=explore), runner)

    name = f"planning_{'prefix' if prefix else 'noprefix'}_{'explore' if explore else 'tools'}"
    assert_prompt_golden(f"{name}.txt", runner.requests[0].prompt)


def test_repair_prompt() -> None:
    cyclic = answer_json(task("a", depends_on=("b",)), task("b", depends_on=("a",)))
    runner = ScriptedRunner([cyclic, VALID_ANSWER])

    planner("ACME").plan(PlanRequest(task="Agregar favoritos"), runner)

    assert_prompt_golden("planning_repair.txt", runner.requests[1].prompt)

"""Prompts of the verification step: the E2E brief (planner) and the E2E executor (pi).

Artifacts are in English; the brief and the test follow the language of the owner's
task, which is what the people reading them speak.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.planning.domain.validation import topological_order

if TYPE_CHECKING:
    from herdr_kit.harness.domain.harness import Harness
    from herdr_kit.orchestration.domain.run import RunState
    from herdr_kit.planning.domain.plan import Plan

BRIEF_MAX_LINES = 60
VERIFICATION_TEMPLATES = (
    "verification.brief",
    "verification.brief_api_contract",
    "verification.brief_qa_contract",
    "verification.guard_rules",
    "verification.e2e_agent",
    "verification.e2e_repair",
)
"""Every harness template the verification step renders."""


def brief_prompt(plan: Plan, state: RunState, qa_contract: str | None, harness: Harness) -> str:
    """Ask the planner for a focused E2E brief of what this run changed."""
    api_section = (
        harness.render("verification.brief_api_contract", api_contract=plan.api_contract.strip())
        + "\n\n"
        if plan.api_contract
        else ""
    )
    qa_section = (
        harness.render("verification.brief_qa_contract", qa_contract=qa_contract.strip()) + "\n\n"
        if qa_contract
        else ""
    )
    return harness.render(
        "verification.brief",
        task=state.task.strip(),
        scope=plan.scope.strip(),
        api_contract_section=api_section,
        tasks=_tasks(plan),
        qa_contract_section=qa_section,
        max_lines=str(BRIEF_MAX_LINES),
    )


def guard_rules(test_file: str, harness: Harness) -> str:
    """What the host-side guard checks after the agent's step, stated up front."""
    return harness.render("verification.guard_rules", test_file=test_file)


def e2e_agent_prompt(
    brief: str, state: RunState, *, test_file: str, command: str, harness: Harness
) -> str:
    """Ask the executor to write the test file, without the app to run it against."""
    return harness.render(
        "verification.e2e_agent",
        run_id=str(state.run_id),
        command=command,
        test_file=test_file,
        guard_rules=guard_rules(test_file, harness),
        brief=brief.strip(),
    )


def e2e_repair_prompt(*, test_file: str, command: str, failure: str, harness: Harness) -> str:
    """Ask the executor to fix its test after a failed deterministic run (one round)."""
    return harness.render(
        "verification.e2e_repair",
        test_file=test_file,
        command=command,
        guard_rules=guard_rules(test_file, harness),
        failure=failure.strip(),
    )


def _tasks(plan: Plan) -> str:
    lines: list[str] = []
    for task_id in topological_order(plan):
        task = plan.task(task_id)
        if task is None:
            continue
        lines.append(f"- {task.id} ({task.repo}): {task.title}")
        lines += [f"  - [ ] {criterion}" for criterion in task.acceptance]
    return "\n".join(lines)

"""PlanTask: owner task -> validated plan through one agent run (plus one repair)."""

from __future__ import annotations

import pytest
from support.harness import builtin_harness
from support.planning_fakes import (
    VALID_ANSWER,
    FakeParentContext,
    ScriptedRunner,
    answer_json,
    answer_task,
)
from support.planning_fixtures import DIGESTS, PARENT_DIR, flow_document

from herdr_kit.flow.domain.config import FlowConfig
from herdr_kit.planning.application.plan_task import (
    InvalidTicketError,
    ManifestMissingError,
    PlanRejectedError,
    PlanRequest,
    PlanTask,
)
from herdr_kit.shared.agent_fallback import BackendSwitch, FallbackRunner
from herdr_kit.shared.ports.agent_runner import AgentQuotaExceeded, ToolPolicy
from herdr_kit.workspace.domain.file_policy import SECRET_GLOBS

REQUEST = PlanRequest(task="Agregar favoritos de propiedades")


def planner(context: FakeParentContext | None = None, prefix: str | None = "ACME") -> PlanTask:
    config = FlowConfig.from_document(flow_document(prefix), "flow.json")
    return PlanTask(context or FakeParentContext(), config, PARENT_DIR, builtin_harness())


def test_a_valid_answer_becomes_the_plan() -> None:
    runner = ScriptedRunner([VALID_ANSWER])

    outcome = planner().plan(REQUEST, runner)

    assert [t.id for t in outcome.plan.tasks] == ["api", "screen"]
    assert outcome.plan.task("api").branch == "api"  # type: ignore[union-attr]
    assert outcome.plan.api_contract == "POST /things"
    assert outcome.backend == "claude"
    assert outcome.attempts == 1


def test_the_prompt_carries_the_manifest_digests_and_naming_rules() -> None:
    runner = ScriptedRunner([VALID_ANSWER])

    planner().plan(REQUEST, runner)

    prompt = runner.requests[0].prompt
    assert "Agregar favoritos de propiedades" in prompt
    assert "acme-be" in prompt
    assert "npm run dev" in prompt
    assert DIGESTS["Acme-be"].strip() in prompt
    assert DIGESTS["Acme-fe"].strip() in prompt
    assert "qa-lab" in prompt  # listed, but marked as not plannable
    assert "Invented roadmap" in prompt
    assert "AuthKey_TEST.p8" not in prompt
    assert '"branch_slug"' in prompt  # the JSON schema
    assert "same language as the owner's task" in prompt


def test_a_fenced_json_answer_is_accepted() -> None:
    runner = ScriptedRunner([f"Here is the plan:\n```json\n{VALID_ANSWER}\n```\nDone."])

    assert len(planner().plan(REQUEST, runner).plan.tasks) == 2


def test_an_invalid_plan_is_repaired_once_with_its_violations() -> None:
    cyclic = answer_json(answer_task("a", depends_on=("b",)), answer_task("b", depends_on=("a",)))
    runner = ScriptedRunner([cyclic, VALID_ANSWER])

    outcome = planner().plan(REQUEST, runner)

    assert outcome.attempts == 2
    repair = runner.requests[1].prompt
    assert "dependency cycle among tasks: a, b" in repair
    assert cyclic in repair


def test_an_answer_that_is_not_json_counts_as_invalid() -> None:
    runner = ScriptedRunner(["I cannot plan this.", VALID_ANSWER])

    assert planner().plan(REQUEST, runner).attempts == 2
    assert "not JSON" in runner.requests[1].prompt


def test_a_schema_violation_counts_as_invalid() -> None:
    runner = ScriptedRunner(['{"scope": "x"}', VALID_ANSWER])

    assert planner().plan(REQUEST, runner).attempts == 2
    assert "tasks" in runner.requests[1].prompt


def test_two_invalid_answers_fail_with_the_violations() -> None:
    bad = answer_json(answer_task("a", "qa-lab"))
    runner = ScriptedRunner([bad, bad])

    with pytest.raises(PlanRejectedError) as caught:
        planner().plan(REQUEST, runner)

    assert any("not a development repo" in v for v in caught.value.violations)
    assert len(runner.requests) == 2


def test_a_ticket_prefixes_every_branch() -> None:
    runner = ScriptedRunner([VALID_ANSWER])

    outcome = planner().plan(PlanRequest("x", ticket="acme-123"), runner)

    assert {t.branch for t in outcome.plan.tasks} == {"acme-123-api", "acme-123-screen"}
    assert "acme-123-" in runner.requests[0].prompt


def test_a_ticket_with_another_prefix_is_refused() -> None:
    with pytest.raises(InvalidTicketError, match="ACME"):
        planner().plan(PlanRequest("x", ticket="ABC-1"), ScriptedRunner())


def test_a_malformed_ticket_is_refused() -> None:
    with pytest.raises(InvalidTicketError):
        planner().plan(PlanRequest("x", ticket="not a ticket"), ScriptedRunner())


def test_without_a_configured_prefix_the_ticket_does_not_change_branches() -> None:
    runner = ScriptedRunner([VALID_ANSWER])

    outcome = planner(prefix=None).plan(PlanRequest("x", ticket="ACME-1"), runner)

    assert outcome.plan.task("api").branch == "api"  # type: ignore[union-attr]


def test_a_branch_too_long_once_prefixed_is_a_violation() -> None:
    long_slug = answer_json(answer_task("a", branch_slug="a" * 52))
    runner = ScriptedRunner([long_slug, long_slug])

    with pytest.raises(PlanRejectedError) as caught:
        planner().plan(PlanRequest("x", ticket="ACME-123"), runner)

    assert any("at most 60" in v for v in caught.value.violations)


def test_a_task_id_too_long_for_the_ticket_suffix_is_a_violation() -> None:
    long_id = answer_json(answer_task("a" * 20, branch_slug="a"))
    runner = ScriptedRunner([long_id, long_id])

    with pytest.raises(PlanRejectedError) as caught:
        planner().plan(PlanRequest("x", ticket="ACME-123"), runner)

    assert any("32-char limit" in v for v in caught.value.violations)


def test_the_prompt_gives_each_repo_its_branch_and_task_id_budgets() -> None:
    runner = ScriptedRunner([VALID_ANSWER])

    planner().plan(PlanRequest("x", ticket="ACME-123"), runner)

    prompt = runner.requests[0].prompt
    assert "- max branch_slug length: 51" in prompt  # 60 - len('acme-123-')
    assert "- max task id length: 19" in prompt  # 32 - len('be-review') - 1 - len('123')


def test_no_tools_by_default() -> None:
    runner = ScriptedRunner([VALID_ANSWER])

    planner().plan(REQUEST, runner)

    assert runner.requests[0].tools is ToolPolicy.NONE
    assert runner.requests[0].cwd == PARENT_DIR


def test_explore_runs_read_only_with_secrets_denied_when_the_runner_can_deny() -> None:
    runner = ScriptedRunner([VALID_ANSWER])

    planner().plan(PlanRequest("x", explore=True), runner)

    assert runner.requests[0].tools is ToolPolicy.READ_ONLY
    assert runner.requests[0].denied_paths == SECRET_GLOBS


def test_the_prompt_requires_goal_and_empirical_check_when_parent_documents_define_them() -> None:
    runner = ScriptedRunner([VALID_ANSWER])

    planner().plan(REQUEST, runner)

    prompt = runner.requests[0].prompt
    assert "`design-principles.md` or `project-goals.md`" in prompt
    assert "which project or subsystem goal it advances" in prompt
    assert "empirical verification check in `acceptance`" in prompt


def test_explore_stays_tool_less_on_a_runner_that_cannot_deny_paths() -> None:
    runner = ScriptedRunner([VALID_ANSWER], name="pi", path_denies=False)

    planner().plan(PlanRequest("x", explore=True), runner)

    assert runner.requests[0].tools is ToolPolicy.NONE


def test_a_quota_switch_mid_explore_retries_tool_less_on_the_fallback() -> None:
    switches: list[BackendSwitch] = []
    claude = ScriptedRunner([AgentQuotaExceeded("claude: usage limit")])
    pi = ScriptedRunner([VALID_ANSWER], name="pi", path_denies=False)
    runner = FallbackRunner(claude, pi, on_switch=switches.append)

    outcome = planner().plan(PlanRequest("x", explore=True), runner)

    assert outcome.backend == "pi"
    assert [s.to_backend for s in switches] == ["pi"]
    assert pi.requests[0].tools is ToolPolicy.NONE


def test_a_parent_without_manifest_is_refused() -> None:
    with pytest.raises(ManifestMissingError, match="herdr-init"):
        planner(FakeParentContext(manifest=None)).plan(REQUEST, ScriptedRunner())

"""``ProposeHarness``: mined failures in, one validated LLM proposal out."""

from __future__ import annotations

import json
import re

import pytest
from support.harness import builtin_harness
from support.planning_fakes import ScriptedRunner

from herdr_kit.orchestration.application.propose_harness import (
    NothingToProposeError,
    ProposalOutcome,
    ProposeHarness,
)
from herdr_kit.orchestration.domain.failure_mining import RunJournal
from herdr_kit.orchestration.domain.harness_proposal import ProposalError
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.shared.ports.agent_runner import AgentRunnerError, ToolPolicy

SECRET = "ANTHROPIC_API_KEY=sk-abcdefghijklmnopqrstuvwx"  # noqa: S105 (a fake secret)
CAPPED_FILE = "/p/.herdr/runs/r1/IMPOSSIBLE/t1.md"
MISSING_FILE = "/p/.herdr/runs/r1/IMPOSSIBLE/t2.md"
GUARD = "verification.guard_rules"


def entry(kind: str, **detail: str) -> JournalEntry:
    return JournalEntry("2026-12-09T10:00:00+00:00", kind, detail)


def journal(harness: str, *events: JournalEntry) -> RunJournal:
    return RunJournal("r1", (entry("agent_call", role="planner", harness=harness), *events))


def failing_runs() -> list[RunJournal]:
    harness = str(builtin_harness().id)
    return [
        journal(
            harness,
            entry("verification", verdict="failed", report="/p/report.md"),
            entry("impossible", task="t1", path=CAPPED_FILE),
            entry("impossible", task="t2", path=MISSING_FILE),
        ),
        journal("other@1+cccc", entry("planning_failed")),
    ]


def answer(templates: dict[str, str], rationale: str = "tighter guard") -> str:
    return json.dumps({"templates": templates, "rationale": rationale})


def guard_text() -> str:
    return builtin_harness().template(GUARD).text


def propose(runner: ScriptedRunner, runs: list[RunJournal]) -> ProposalOutcome:
    files = {CAPPED_FILE: f"cannot: {SECRET} " + "y" * 3000}
    return ProposeHarness(runner, files.get, cwd="/p").propose(builtin_harness(), runs)


def test_a_proposal_comes_from_the_failures_of_the_selected_harness_only() -> None:
    runner = ScriptedRunner([answer({GUARD: guard_text() + "\nNever skip a step."})])

    outcome = propose(runner, failing_runs())

    request = runner.requests[0]
    assert request.tools is ToolPolicy.NONE
    assert request.cwd == "/p"
    prompt = request.prompt
    assert "Template verification.guard_rules" in prompt
    assert "Template flow.findings" in prompt
    assert "Template planning.plan" not in prompt  # other harness's planning failure
    assert "Template flow.gate_brief" not in prompt
    assert CAPPED_FILE in prompt
    assert SECRET not in prompt
    assert "y" * 3000 not in prompt
    assert MISSING_FILE in prompt  # in the failure report, but no excerpt
    assert f"Why a task was capped: {MISSING_FILE}" not in prompt
    assert outcome.source == builtin_harness().id
    assert outcome.version == "2"
    assert dict(outcome.proposal.templates) == {GUARD: guard_text() + "\nNever skip a step."}
    assert outcome.proposal.rationale == "tighter guard"


@pytest.mark.parametrize(
    "runs",
    [[], [journal("other@1+cccc", entry("planning_failed"))], [journal(str(builtin_harness().id))]],
)
def test_nothing_to_propose_without_failures_and_no_llm_call(runs: list[RunJournal]) -> None:
    runner = ScriptedRunner([])

    with pytest.raises(NothingToProposeError, match=re.escape(str(builtin_harness().id))):
        propose(runner, runs)

    assert runner.requests == []


def test_an_answer_that_is_not_json_is_a_proposal_error() -> None:
    with pytest.raises(ProposalError, match="not JSON"):
        propose(ScriptedRunner(["sure, here you go"]), failing_runs())


def test_a_key_outside_the_targets_is_refused() -> None:
    runner = ScriptedRunner([answer({"flow.gate_brief": "relax"})])

    with pytest.raises(ProposalError, match=re.escape("flow.gate_brief")):
        propose(runner, failing_runs())


def test_an_llm_failure_propagates() -> None:
    with pytest.raises(AgentRunnerError, match="down"):
        propose(ScriptedRunner([AgentRunnerError("claude: down")]), failing_runs())

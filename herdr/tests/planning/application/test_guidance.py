"""The parent's goals and principles reach the planner in full, not as a summary."""

from __future__ import annotations

from dataclasses import replace

import pytest
from support.harness import builtin_harness
from support.planning_fakes import VALID_ANSWER, FakeParentContext, ScriptedRunner
from support.planning_fixtures import PARENT_DIR, acme_manifest, flow_document
from support.prompt_golden import assert_prompt_golden

from herdr_kit.flow.domain.config import FlowConfig
from herdr_kit.planning.application.guidance import MAX_GUIDANCE_BYTES, load_guidance
from herdr_kit.planning.application.plan_task import PlanRequest, PlanTask

GOALS = """# Project Goals

- **Goal:** the list feels instant
- **Metric:** p95 of GET /things
- **Threshold:** under $200 ms
- **Verification command:** `npm run bench -- --p95 200`
"""
PRINCIPLES = "# Design Principles\n\n- **Principle:** boring over clever\n"


def prompt_for(documents: dict[str, str]) -> str:
    config = FlowConfig.from_document(flow_document("ACME"), "flow.json")
    context = FakeParentContext(documents=documents)
    runner = ScriptedRunner([VALID_ANSWER])
    PlanTask(context, config, PARENT_DIR, builtin_harness()).plan(PlanRequest("Agregar x"), runner)
    return runner.requests[0].prompt


def test_the_prompt_carries_both_documents_verbatim_and_their_rule() -> None:
    prompt = prompt_for({"project-goals.md": GOALS, "design-principles.md": PRINCIPLES})

    assert GOALS.strip() in prompt
    assert PRINCIPLES.strip() in prompt
    assert "Never invent" in prompt
    assert_prompt_golden("planning_guidance.txt", prompt)


def test_one_document_is_enough_and_the_other_is_not_mentioned_as_given() -> None:
    prompt = prompt_for({"design-principles.md": PRINCIPLES})

    assert '<document name="design-principles.md">' in prompt
    assert '<document name="project-goals.md">' not in prompt


def test_a_parent_without_them_gets_no_guidance_rule() -> None:
    for documents in ({}, {"project-goals.md": " \n"}):
        prompt = prompt_for(documents)

        assert "project_guidance" not in prompt
        assert "project-goals.md" not in prompt


def guidance_text(text: str) -> str:
    [document] = load_guidance(FakeParentContext(documents={"project-goals.md": text}))
    return document.text


@pytest.mark.parametrize(
    "line",
    [
        "`CI=1 uv run pytest tests/perf/test_p95.py`",
        "`pytest tests/integration/benchmarks/listings/p95.py`",
        "`npm --prefix apps/mobile/src/perf2/benchmarks/home run bench`",
        "`AUTH_EMULATOR=1 npm test`",
        "`API_TOKEN=$TOKEN npm run bench`",
        "**Auth:** login under 300 ms",
        "max tokens: 2000 per run",
    ],
)
def test_goals_and_commands_reach_the_planner_as_written(line: str) -> None:
    assert guidance_text(line) == line


@pytest.mark.parametrize(
    "secret",
    [
        "API_TOKEN=abc123",
        "DB_PASSWORD='hunter2-prod'",
        "ghp_" + "a1" * 12,
        "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----",
    ],
)
def test_credentials_are_masked(secret: str) -> None:
    text = guidance_text(f"before\n{secret}\n")

    assert "***" in text
    assert secret not in text


def test_a_byte_order_mark_is_not_content() -> None:
    assert load_guidance(FakeParentContext(documents={"project-goals.md": "\ufeff\n"})) == ()
    assert guidance_text("\ufeff# Goals") == "# Goals"


def test_a_document_given_in_full_is_not_also_summarised() -> None:
    manifest = acme_manifest()
    stale = replace(manifest.docs[1], path="project-goals.md", summary="STALE 500 ms")
    context = FakeParentContext(
        manifest=replace(manifest, docs=(*manifest.docs, stale)),
        documents={"project-goals.md": GOALS},
    )
    config = FlowConfig.from_document(flow_document("ACME"), "flow.json")
    planner = PlanTask(context, config, PARENT_DIR, builtin_harness())

    prompt = planner.prepare(PlanRequest("x")).prompt

    assert "STALE" not in prompt
    assert "Invented roadmap" in prompt


def test_a_long_document_is_cut_at_a_line_and_says_so() -> None:
    line = "- **Threshold:** under 200 ms, año\n"
    long = line * (MAX_GUIDANCE_BYTES // len(line.encode()) + 5)

    [document] = load_guidance(FakeParentContext(documents={"project-goals.md": long}))

    assert document.truncated
    assert len(document.text.encode()) <= MAX_GUIDANCE_BYTES
    assert set(document.text.splitlines()) == {line.strip()}
    assert 'name="project-goals.md" truncated="true"' in prompt_for({"project-goals.md": long})


def test_a_document_of_exactly_the_cap_is_whole() -> None:
    text = "x" * MAX_GUIDANCE_BYTES

    [document] = load_guidance(FakeParentContext(documents={"project-goals.md": text}))

    assert not document.truncated
    assert document.text == text

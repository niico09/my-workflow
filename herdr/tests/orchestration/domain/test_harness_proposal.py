"""The pure half of ``herdr-orq propose``: targets, meta-prompt, answer validation, version."""

from __future__ import annotations

import pytest

from herdr_kit.orchestration.domain.failure_mining import Failure, FailureKind, HarnessFailures
from herdr_kit.orchestration.domain.harness_proposal import (
    EVOLVABLE,
    IMPOSSIBLE_MAX_CHARS,
    IMPOSSIBLE_MAX_FILES,
    ImpossibleExcerpt,
    ProposalError,
    TargetTemplate,
    build_proposal_prompt,
    bump_version,
    impossible_locators,
    parse_proposal,
    target_keys,
)
from herdr_kit.orchestration.domain.run_report import Rate

HARNESS = "herdr@1+aaaa1111bbbb"
SECRET = "ANTHROPIC_API_KEY=sk-abcdefghijklmnopqrstuvwx"  # noqa: S105 (a fake secret)
NEVER_EVOLVABLE_PREFIXES = ("workspace.", "flow.pr_", "flow.stacked_", "flow.commit_msg_")
NEVER_EVOLVABLE = {
    "flow.gate_brief",
    "flow.gate_skills",
    "flow.findings_approved",
    "flow.findings_apply",
    "flow.delivery",
    "flow.onboarding_ack",
    "flow.onboarding_task",
    "flow.orchestrator_brief",
}


def group(*failures: Failure) -> HarnessFailures:
    def rate(kind: FailureKind) -> Rate:
        return Rate(sum(f.kind is kind for f in failures), 10)

    return HarnessFailures(
        harness=HARNESS,
        runs=10,
        tasks=10,
        planning_failed=rate(FailureKind.PLANNING_FAILED),
        first_review_failed=rate(FailureKind.FIRST_REVIEW_FAILED),
        capped=rate(FailureKind.CAPPED),
        verification_failed=rate(FailureKind.VERIFICATION_FAILED),
        failures=failures,
    )


def failure(kind: FailureKind, locator: str = "-", task: str | None = "t1") -> Failure:
    return Failure("r1", task, kind, locator)


def target(key: str, text: str = "Do $task well.", *names: str) -> TargetTemplate:
    return TargetTemplate(key, text, frozenset(names or ("task",)))


# --- target selection -------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (FailureKind.PLANNING_FAILED, ("planning.plan", "planning.repair")),
        (
            FailureKind.VERIFICATION_FAILED,
            (
                "verification.brief",
                "verification.guard_rules",
                "verification.e2e_agent",
                "verification.e2e_repair",
            ),
        ),
        (FailureKind.FIRST_REVIEW_FAILED, ("flow.developer_contract", "flow.findings")),
        (FailureKind.CAPPED, ("flow.findings", "flow.developer_contract")),
    ],
)
def test_each_failure_kind_selects_its_templates(
    kind: FailureKind, expected: tuple[str, ...]
) -> None:
    assert target_keys(group(failure(kind))) == expected


def test_targets_are_deduplicated_in_kind_order_and_kinds_without_failures_select_none() -> None:
    chosen = target_keys(
        group(failure(FailureKind.CAPPED), failure(FailureKind.FIRST_REVIEW_FAILED))
    )

    assert chosen == ("flow.developer_contract", "flow.findings")
    assert target_keys(group()) == ()


def test_review_gates_and_control_signals_are_never_evolvable() -> None:
    every_target = {key for keys in EVOLVABLE.values() for key in keys}

    assert not every_target & NEVER_EVOLVABLE
    assert not [key for key in every_target if key.startswith(NEVER_EVOLVABLE_PREFIXES)]


def test_impossible_locators_are_the_capped_impossible_files_at_most_five() -> None:
    capped = [
        failure(FailureKind.CAPPED, f"/p/.herdr/runs/r1/IMPOSSIBLE/t{n}.md", f"t{n}")
        for n in range(7)
    ]
    chosen = impossible_locators(
        group(
            failure(FailureKind.CAPPED, "round 3"),
            failure(FailureKind.VERIFICATION_FAILED, "/p/IMPOSSIBLE/x.md"),
            capped[0],
            capped[0],
            *capped[1:],
        )
    )

    assert chosen == tuple(f.locator for f in capped[:IMPOSSIBLE_MAX_FILES])


# --- meta-prompt ------------------------------------------------------------------


def test_the_prompt_carries_failures_excerpts_and_targets_with_their_rules() -> None:
    long_text = f"why: {SECRET} " + "x" * 5000
    excerpt = ImpossibleExcerpt.of("/p/IMPOSSIBLE/t1.md", long_text)
    prompt = build_proposal_prompt(
        group(failure(FailureKind.CAPPED, "/p/IMPOSSIBLE/t1.md")),
        (target("flow.findings", "Fix $findings in $$5.", "findings"),),
        (excerpt,),
    )

    assert '"harness": "herdr@1+aaaa1111bbbb"' in prompt
    assert '"locator": "/p/IMPOSSIBLE/t1.md"' in prompt
    assert "/p/IMPOSSIBLE/t1.md" in prompt
    assert SECRET not in prompt
    assert len(excerpt.text) == IMPOSSIBLE_MAX_CHARS
    assert "x" * (IMPOSSIBLE_MAX_CHARS - 100) in prompt
    assert "x" * (IMPOSSIBLE_MAX_CHARS + 1) not in prompt
    assert "flow.findings" in prompt
    assert '["findings"]' in prompt
    assert "Fix $findings in $$5." in prompt
    assert '{"templates": {"<key>": "<new text>"}, "rationale": "<why>"}' in prompt
    assert "every $placeholder" in prompt
    assert "$$" in prompt
    assert "must not change what the review gates check" in prompt


# --- answer validation ------------------------------------------------------------


def test_a_valid_answer_keeps_only_the_changed_templates() -> None:
    targets = (target("planning.plan"), target("planning.repair", "Repair $task."))
    proposal = parse_proposal(
        {
            "templates": {
                "planning.plan": "Plan $task carefully.",
                "planning.repair": "Repair $task.",
            },
            "rationale": "plans failed",
        },
        targets,
    )

    assert dict(proposal.templates) == {"planning.plan": "Plan $task carefully."}
    assert proposal.rationale == "plans failed"


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ("not an object", "a JSON object"),
        ({"templates": {}, "rationale": "r"}, "a JSON object"),
        ({"templates": {"planning.plan": 3}, "rationale": "r"}, "a JSON object"),
        ({"templates": {"planning.plan": "Plan $task!"}}, "a JSON object"),
        ({"templates": {"flow.gate_brief": "x"}, "rationale": "r"}, "flow.gate_brief"),
        ({"templates": {"planning.plan": "Plan $tsk!"}, "rationale": "r"}, "planning.plan"),
        ({"templates": {"planning.plan": "Plan task!"}, "rationale": "r"}, "planning.plan"),
        ({"templates": {"planning.plan": "Costs $5 $task"}, "rationale": "r"}, "planning.plan"),
        ({"templates": {"planning.plan": "Do $task well."}, "rationale": "r"}, "changes no"),
    ],
)
def test_invalid_answers_are_refused_naming_the_key_without_echoing_text(
    payload: object, message: str
) -> None:
    with pytest.raises(ProposalError, match=message) as caught:
        parse_proposal(payload, (target("planning.plan"),))

    assert "Plan" not in str(caught.value)
    assert "Costs" not in str(caught.value)


# --- version ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after"),
    [("1", "2"), ("1.4", "1.5"), ("1.9", "1.10"), ("2.0.0", "2.0.1"), ("beta", "beta.1")],
)
def test_bump_version(before: str, after: str) -> None:
    assert bump_version(before) == after

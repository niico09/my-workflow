"""validate_plan: every invariant a plan must hold before it is persisted or dispatched."""

from __future__ import annotations

import pytest
from support.planning_fixtures import acme_targets, plan, task

from herdr_kit.planning.domain.naming import MAX_BRANCH, RUN_TOKEN_LEN
from herdr_kit.planning.domain.plan import MAX_TASKS, Plan
from herdr_kit.planning.domain.validation import PlanInvalid, topological_order, validate_plan


def violations(candidate: Plan, prefix: str | None = "ACME") -> tuple[str, ...]:
    with pytest.raises(PlanInvalid) as caught:
        validate_plan(candidate, acme_targets(prefix))
    return caught.value.violations


def test_a_contract_first_back_and_front_plan_is_valid() -> None:
    candidate = plan(
        task("api", "acme-be", touches=("functions/src/routes",)),
        task("screen", "acme-fe", depends_on=(), touches=("app/",)),
        contract="POST /things -> 201",
    )

    assert validate_plan(candidate, acme_targets()) is candidate


@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        (plan(), "the plan has no tasks"),
        (
            plan(*(task(f"t{n}", branch=f"t{n}") for n in range(MAX_TASKS + 1))),
            f"the plan has {MAX_TASKS + 1} tasks; at most {MAX_TASKS} are allowed",
        ),
        (plan(task("a"), task("a", branch="other")), "task id 'a' is used more than once"),
        (plan(task("Bad_Id")), "task id 'Bad_Id' is not a lowercase slug"),
        (plan(task("a", depends_on=("ghost",))), "task 'a' depends on unknown task 'ghost'"),
        (plan(task("a", depends_on=("a",))), "task 'a' depends on itself"),
        (
            plan(task("a", "nowhere")),
            "task 'a': repo 'nowhere' is not in the parent manifest "
            "(registrable repos: acme-be, acme-fe)",
        ),
        (
            plan(task("a", "qa-lab")),
            "task 'a': repo 'qa-lab' is qa, not a development repo herdr-flow can drive",
        ),
        (plan(task("a", branch="feat/a")), "task 'a': branch 'feat/a' must not contain '/'"),
        (plan(task("a", branch="Feat-A")), "task 'a': branch 'Feat-A' is not a lowercase slug"),
        (
            plan(task("a", branch="x"), task("b", branch="x")),
            "tasks 'a' and 'b' use the same branch 'x' in repo 'acme-be'",
        ),
    ],
)
def test_each_invariant_reports_its_violation(candidate: Plan, expected: str) -> None:
    assert expected in violations(candidate)


def test_a_long_descriptive_branch_no_longer_counts_against_agent_names() -> None:
    validate_plan(plan(task("a", branch="a" * MAX_BRANCH)), acme_targets())


def test_a_branch_past_the_git_sanity_length_is_rejected() -> None:
    found = violations(plan(task("a", branch="a" * (MAX_BRANCH + 1))))

    assert (
        f"task 'a': branch is {MAX_BRANCH + 1} characters; at most {MAX_BRANCH} are allowed"
        in found
    )


def test_the_agent_suffix_must_fit_the_herdr_limit() -> None:
    # be-review (9) + '-' + ticket number '123' (3) + 20-char id = 33 > 32
    found = violations_with_ticket(plan(task("a" * 20, branch="x")), "ACME-123")

    assert any("agent suffix '123" in v and "32-char limit" in v for v in found), found


def test_the_longest_task_id_that_fits_is_accepted() -> None:
    validate_plan(plan(task("a" * 19, branch="x")), acme_targets(), ticket="ACME-123")


def test_without_a_ticket_the_suffix_budget_reserves_a_full_run_token() -> None:
    fits = 32 - len("be-review") - 1 - RUN_TOKEN_LEN

    validate_plan(plan(task("a" * fits, branch="x")), acme_targets())
    assert any("32-char limit" in v for v in violations(plan(task("a" * (fits + 1)))))


def test_task_ids_whose_suffixes_collide_are_rejected() -> None:
    found = violations(plan(task("a-b", branch="x"), task("ab", branch="y")))

    assert (
        "tasks 'a-b' and 'ab' would get the same agent suffix (ids differ only by dashes)" in found
    )


def violations_with_ticket(candidate: Plan, ticket: str) -> tuple[str, ...]:
    with pytest.raises(PlanInvalid) as caught:
        validate_plan(candidate, acme_targets(), ticket=ticket)
    return caught.value.violations


def test_unregistered_repos_use_the_registration_default_agent_names() -> None:
    from support.planning_fixtures import PARENT_DIR, acme_manifest  # noqa: PLC0415

    from herdr_kit.planning.domain.targets import targets_from  # noqa: PLC0415

    targets = targets_from(acme_manifest(), None, PARENT_DIR)

    assert targets["acme-be"].worker == "acme-be-1"
    assert targets["acme-be"].suffix_budget == 32 - len("acme-be-review") - 1
    assert targets["acme-be"].commit_key_prefix is None
    assert not targets["qa-lab"].registrable


def test_a_cycle_is_reported_with_its_members() -> None:
    found = violations(
        plan(
            task("a", depends_on=("c",)),
            task("b", depends_on=("a",)),
            task("c", depends_on=("b",)),
        )
    )

    assert "dependency cycle among tasks: a, b, c" in found


def test_overlapping_touches_in_one_repo_must_be_ordered() -> None:
    found = violations(
        plan(task("a", touches=("functions/src",)), task("b", touches=("functions/src/routes",)))
    )

    assert (
        "tasks 'a' and 'b' both touch 'functions/src' in repo 'acme-be' but neither "
        "depends on the other; order them with depends_on"
    ) in found


def test_overlap_is_fine_when_a_transitive_dependency_orders_the_tasks() -> None:
    candidate = plan(
        task("a", touches=("functions/src",)),
        task("mid", touches=("docs",), depends_on=("a",)),
        task("b", touches=("./functions/src/routes/",), depends_on=("mid",)),
    )

    validate_plan(candidate, acme_targets())


def test_overlap_across_repos_or_disjoint_paths_is_fine() -> None:
    candidate = plan(
        task("a", "acme-be", touches=("src",)),
        task("b", "acme-fe", touches=("src",)),
        task("c", "acme-be", touches=("srcs",)),
    )

    validate_plan(candidate, acme_targets())


def test_a_repo_root_touch_overlaps_everything_in_that_repo() -> None:
    found = violations(plan(task("a", touches=(".",)), task("b", touches=("x/y",))))

    assert any("both touch" in v for v in found), found


def test_all_violations_are_reported_at_once() -> None:
    found = violations(plan(task("a", "nowhere", branch="x/y", depends_on=("ghost",))))

    assert len(found) == 2  # unknown repo (branch unchecked without a repo) + unknown dep


def test_topological_order_puts_dependencies_first_and_keeps_plan_order_otherwise() -> None:
    candidate = plan(task("c", depends_on=("b",)), task("a"), task("b", depends_on=("a",)))

    assert topological_order(candidate) == ("a", "b", "c")

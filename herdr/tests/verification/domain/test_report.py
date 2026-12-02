"""The verification report: verdict from facts, findings in the QA template's shape."""

from __future__ import annotations

from dataclasses import replace

from herdr_kit.verification.domain.e2e import E2eOutcome, E2eVerdict
from herdr_kit.verification.domain.guard import GuardFinding, GuardOutcome
from herdr_kit.verification.domain.integration import (
    IntegrationOutcome,
    IntegrationRefusal,
    MergeConflict,
    MergedTask,
    RepoResult,
)
from herdr_kit.verification.domain.report import (
    PullRequest,
    Verdict,
    VerificationReport,
    findings,
    pr_comment,
    render_report,
)
from herdr_kit.verification.domain.stack import StackOutcome, StackStatus

API = MergedTask("t1", "api", "https://gh/be/pull/1", "origin/api", "api")
CACHE = MergedTask("t2", "cache", "https://gh/be/pull/4", "origin/cache-part2", "cache-part2")
MERGED = IntegrationOutcome(
    (
        RepoResult("acme-be", "/r/integ/acme-be", "main", "integ/r1", (API, CACHE), "a" * 40),
        RepoResult("acme-fe", "/r/integ/acme-fe", "main", None, (), "b" * 40),
    )
)
PASSING = VerificationReport(
    run_id="20261127-021509-favoritos",
    task="Agregar favoritos",
    scope="Favorites for clients",
    parent="Acme",
    generated_at="2026-11-27T03:00:00+00:00",
    prs=(PullRequest("t1", "acme-be", "api", "main", "https://gh/be/pull/1"),),
    integration=MERGED,
    stack=StackOutcome(StackStatus.UP, "acme stack up from qa-lab", "stack/client-up.log"),
    e2e=E2eOutcome(E2eVerdict.PASSED, "runner exited 0", 0, "tests/favoritos.e2e.ts", "npm"),
    evidence=("e2e/run.log", "stack/client-up.log"),
)


def test_a_clean_run_passes_and_lists_everything_it_did() -> None:
    text = render_report(PASSING)

    assert PASSING.verdict is Verdict.PASSED
    assert findings(PASSING) == ()
    for expected in (
        "# QA Run — 20261127-021509-favoritos",
        "Verdict: **PASSED**",
        "| t1 | acme-be | api | main | https://gh/be/pull/1 |",
        "| acme-be | integ/r1 | main | origin/api, origin/cache-part2 | aaaaaaaaaaaa |",
        "| t1 | https://gh/be/pull/1 | origin/api | no |",
        "| t2 | https://gh/be/pull/4 | origin/cache-part2 | yes |",
        "| acme-fe | (detached at base) | main | - | bbbbbbbbbbbb |",
        "- up: acme stack up from qa-lab (log: `evidence/stack/client-up.log`)",
        "- verdict: **passed**",
        "- `evidence/e2e/run.log`",
        "## Findings — Confirmed",
        "## Findings — Suspected (needs reproduction)",
    ):
        assert expected in text


def test_a_conflict_is_a_confirmed_p1_finding_and_fails_the_run() -> None:
    conflicted = IntegrationOutcome(
        MERGED.repos[:1], MergeConflict("acme-be", "cache", ("src/cache.ts",))
    )
    report = replace(PASSING, integration=conflicted, stack=None, e2e=None)

    text = render_report(report)

    assert report.verdict is Verdict.FAILED
    assert report.summary == "verification failed: merge conflict integrating cache into acme-be"
    assert "| F-01 | P1 | - | integration | acme-be |" in text
    assert "## F-01 [P1] merge conflict integrating cache into acme-be" in text
    assert "observed conflicts in src/cache.ts" in text
    assert "- **Confirmed:** yes" in text
    assert "## E2E\n\n- not run" in text


def test_a_refused_task_is_a_confirmed_p1_finding_and_fails_the_run() -> None:
    url = "https://gh/be/pull/422"
    reason = f"could not fetch api-part4 (head of PR {url}, task t1) from origin: gone"
    refused = IntegrationOutcome(
        MERGED.repos[:1], refusal=IntegrationRefusal("acme-be", "t1", url, reason)
    )
    report = replace(PASSING, integration=refused, stack=None, e2e=None)

    text = render_report(report)

    assert report.verdict is Verdict.FAILED
    assert report.summary == f"verification failed: task t1 could not be integrated: {reason}"
    assert f"- **refused** task t1 (acme-be): {reason}" in text
    assert "| F-01 | P1 | - | integration | acme-be |" in text
    assert f"- integration: task t1 could not be integrated: {reason}" in pr_comment(report)


def test_the_e2e_exit_code_decides_even_when_the_agent_failed() -> None:
    agent_died = replace(PASSING.e2e, agent_note="pi: timed out")  # type: ignore[type-var]
    report = replace(PASSING, e2e=agent_died)

    assert report.verdict is Verdict.PASSED
    [suspected] = findings(report)
    assert not suspected.confirmed
    assert "- **Confirmed:** no" in render_report(report)


def test_a_failed_stack_or_e2e_fails_the_run() -> None:
    stack_down = replace(PASSING, stack=StackOutcome(StackStatus.FAILED, "port(s) 4000 busy"))
    e2e_red = replace(
        PASSING, e2e=E2eOutcome(E2eVerdict.FAILED, "runner exited 1", 1, "tests/f.e2e.ts")
    )

    assert stack_down.verdict is Verdict.FAILED
    assert e2e_red.verdict is Verdict.FAILED
    assert [f.flow for f in findings(e2e_red)] == ["e2e"]


def test_skipped_stack_and_e2e_still_pass_on_a_clean_integration() -> None:
    report = replace(
        PASSING,
        stack=StackOutcome(StackStatus.SKIPPED, "no QA harness"),
        e2e=E2eOutcome(E2eVerdict.SKIPPED, "no frontend"),
    )

    assert report.verdict is Verdict.PASSED


def test_an_error_outside_the_steps_fails_and_is_noted() -> None:
    report = replace(PASSING, error="npm ci in /r/integ/acme-be exited 1", notes=("fetch failed",))

    text = render_report(report)

    assert report.verdict is Verdict.FAILED
    assert "- error: npm ci in /r/integ/acme-be exited 1" in text
    assert "- fetch failed" in text


def test_the_pr_comment_is_short_and_has_no_local_paths() -> None:
    comment = pr_comment(PASSING)

    assert "verification of run `20261127-021509-favoritos`: passed" in comment
    assert "- E2E: passed (exit 0)" in comment
    assert "/r/integ" not in comment
    assert len(comment.splitlines()) < 10


def test_the_guard_section_shows_each_round_and_a_rejection_fails_the_run() -> None:
    sneaky = GuardFinding("banned-global", "tests/favoritos.e2e.ts", 4, "a | `b`  " + "x" * 300)
    rejected = GuardOutcome("draft", (sneaky,), ("worktree restored to the integration commit",))
    e2e = E2eOutcome(
        E2eVerdict.FAILED,
        "the guard rejected it",
        None,
        "tests/favoritos.e2e.ts",
        guards=(rejected,),
    )

    report = replace(PASSING, e2e=e2e)
    text = render_report(report)

    assert report.verdict is Verdict.FAILED
    assert report.summary == "verification failed: the guard rejected the E2E agent's changes"
    assert "- draft: **rejected**" in text
    assert "- draft: worktree restored to the integration commit" in text
    row = next(line for line in text.splitlines() if line.startswith("| draft | banned-global"))
    assert "| 4 | a / 'b' x" in row
    assert row.endswith("… |")
    assert [f.flow for f in findings(report)] == ["guard"]  # not also "E2E failed"
    assert "- guard: rejected" in pr_comment(report)


def test_a_passing_guard_is_listed_and_without_e2e_it_is_not_run() -> None:
    assert "## Guard\n\n- not run" in render_report(PASSING)
    passed = replace(PASSING, e2e=replace(PASSING.e2e, guards=(GuardOutcome("draft"),)))  # type: ignore[arg-type]
    assert "- draft: **passed**" in render_report(passed)
    assert passed.verdict is Verdict.PASSED

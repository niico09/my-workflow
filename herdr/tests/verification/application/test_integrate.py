"""IntegrateRun: worktrees per repo, merges in order, abort and stop on a conflict, and
each task merged from its PR's head (the top of a stacked chain) fetched from origin."""

from __future__ import annotations

from support.verification_fakes import FakeGitHost, FakeGitWorkspace, open_pr

from herdr_kit.verification.application.integrate import IntegrateRun
from herdr_kit.verification.application.ports import PrState
from herdr_kit.verification.domain.integration import (
    DevRepo,
    IntegrationRefusal,
    MergeConflict,
    MergedTask,
    RepoIntegration,
    TaskMerge,
)

BE = DevRepo("acme-be", "/w/Acme-be", "main", side="back")
FE = DevRepo("acme-fe", "/w/Acme-fe", "development", side="front", e2e=True)
BRANCH = "integ/20261127-021509-favoritos"
API_PR, CACHE_PR = "https://gh/be/pull/1", "https://gh/be/pull/2"
API = TaskMerge("t1", "acme-1-api", API_PR)
CACHE = TaskMerge("t2", "acme-1-cache", CACHE_PR)
BACK = RepoIntegration(BE, "/r/integ/acme-be", BRANCH, (API, CACHE))
FRONT = RepoIntegration(FE, "/r/integ/acme-fe", None, ())
HOST = {"api": "acme-1-api", "cache": "acme-1-cache"}


def _host(**heads: str) -> FakeGitHost:
    urls = {"api": API_PR, "cache": CACHE_PR}
    return FakeGitHost(heads={urls[name]: open_pr(head) for name, head in heads.items()})


def test_each_repo_gets_a_fresh_worktree_and_its_prs_merged_in_order() -> None:
    git = FakeGitWorkspace()

    outcome = IntegrateRun(git, _host(**HOST)).integrate((BACK, FRONT))

    assert outcome.ok
    assert git.ops == [
        ("discard", "/r/integ/acme-be", BRANCH),
        ("refresh", "/w/Acme-be"),
        ("add", "/r/integ/acme-be", "origin/main", BRANCH),
        ("fetch", "/w/Acme-be", "acme-1-api"),
        ("merge", "/r/integ/acme-be", "origin/acme-1-api"),
        ("fetch", "/w/Acme-be", "acme-1-cache"),
        ("merge", "/r/integ/acme-be", "origin/acme-1-cache"),
        ("discard", "/r/integ/acme-fe", "-"),
        ("refresh", "/w/Acme-fe"),
        ("add", "/r/integ/acme-fe", "origin/development", "-"),
    ]
    back, front = outcome.repos
    assert [t.ref for t in back.merged] == ["origin/acme-1-api", "origin/acme-1-cache"]
    assert not any(t.stack_top for t in back.merged)
    assert back.head is not None
    assert front.merged == ()
    assert outcome.worktree("acme-fe") == "/r/integ/acme-fe"


def test_a_stacked_delivery_merges_the_head_of_its_recorded_pr() -> None:
    git = FakeGitWorkspace()
    host = _host(api="acme-1-api-part4", cache="acme-1-cache")

    outcome = IntegrateRun(git, host).integrate((BACK,))

    assert outcome.ok
    assert ("merge", "/r/integ/acme-be", "origin/acme-1-api-part4") in git.ops
    assert ("merge", "/r/integ/acme-be", "acme-1-api") not in git.ops
    assert outcome.merged[0] == MergedTask(
        "t1", "acme-1-api", API_PR, "origin/acme-1-api-part4", "acme-1-api-part4"
    )
    assert outcome.merged[0].stack_top
    assert host.viewed == [API_PR, CACHE_PR]


def test_a_task_without_pr_merges_its_own_branch() -> None:
    git = FakeGitWorkspace()
    no_pr = RepoIntegration(BE, "/r/integ/acme-be", BRANCH, (TaskMerge("t1", "acme-1-api"),))

    outcome = IntegrateRun(git, FakeGitHost()).integrate((no_pr,))

    assert outcome.ok
    assert outcome.merged == (MergedTask("t1", "acme-1-api", None, "acme-1-api"),)
    assert "fetch" not in git.kinds()


def test_a_head_that_cannot_be_fetched_refuses_the_integration_without_falling_back() -> None:
    git = FakeGitWorkspace(unfetchable={"acme-1-api-part4"})

    outcome = IntegrateRun(git, _host(api="acme-1-api-part4")).integrate((BACK,))

    assert not outcome.ok
    assert outcome.refusal is not None
    assert outcome.refusal.task_id == "t1"
    assert "could not fetch acme-1-api-part4" in outcome.refusal.reason
    assert "merge" not in git.kinds()
    assert outcome.repos[0].merged == ()
    assert outcome.repos[0].head is None


def test_an_unreadable_pr_refuses_the_integration() -> None:
    git = FakeGitWorkspace()

    outcome = IntegrateRun(git, FakeGitHost()).integrate((BACK,))

    assert outcome.refusal == IntegrationRefusal(
        "acme-be",
        "t1",
        API_PR,
        f"could not read PR {API_PR} of task t1: no pull request found for {API_PR}",
    )
    assert "merge" not in git.kinds()


def test_a_closed_pr_is_refused_without_fetching_it() -> None:
    git = FakeGitWorkspace()
    host = FakeGitHost(heads={API_PR: open_pr("acme-1-api", state=PrState.CLOSED)})

    outcome = IntegrateRun(git, host).integrate((BACK,))

    assert outcome.refusal is not None
    assert outcome.refusal.reason == (
        f"PR {API_PR} of task t1 was closed without being merged (head acme-1-api)"
    )
    assert "fetch" not in git.kinds()


def test_a_pr_merged_into_the_base_is_skipped_without_fetching_it() -> None:
    git = FakeGitWorkspace(unfetchable={"acme-1-api"})
    host = _host(**HOST)
    host.heads[API_PR] = open_pr("acme-1-api", state=PrState.MERGED)

    outcome = IntegrateRun(git, host).integrate((BACK,))

    assert outcome.ok
    assert [t.task_id for t in outcome.merged] == ["t2"]
    assert outcome.notes == (f"acme-be: task t1 skipped: PR {API_PR} is already merged into main",)
    assert ("fetch", BE.checkout, "acme-1-api") not in git.ops


def test_a_pr_merged_into_a_lower_part_is_skipped_when_the_base_has_its_head() -> None:
    git = FakeGitWorkspace(in_base={"abc123"})
    host = _host(**HOST)
    host.heads[API_PR] = open_pr("acme-1-api", "acme-1-api-part0", PrState.MERGED, "abc123")

    outcome = IntegrateRun(git, host).integrate((BACK,))

    assert outcome.ok
    assert [t.task_id for t in outcome.merged] == ["t2"]
    assert outcome.notes == (
        f"acme-be: task t1 skipped: PR {API_PR} was merged into acme-1-api-part0 and main "
        "already contains its head acme-1-api (abc123)",
    )


def test_a_pr_merged_into_a_lower_part_is_refused_when_the_base_lacks_its_head() -> None:
    git = FakeGitWorkspace()
    host = FakeGitHost(
        heads={API_PR: open_pr("acme-1-api", "acme-1-api-part0", PrState.MERGED, "abc123")}
    )

    outcome = IntegrateRun(git, host).integrate((BACK,))

    assert outcome.refusal is not None
    assert outcome.refusal.reason == (
        f"PR {API_PR} of task t1 was merged into acme-1-api-part0, not main, and main "
        "does not contain its head acme-1-api (abc123)"
    )
    assert "fetch" not in git.kinds()
    assert "merge" not in git.kinds()


def test_a_conflict_is_aborted_and_stops_the_integration() -> None:
    git = FakeGitWorkspace(conflicts={"origin/acme-1-cache": ("src/cache.ts", "src/api.ts")})

    outcome = IntegrateRun(git, _host(**HOST)).integrate((BACK, FRONT))

    assert not outcome.ok
    assert outcome.conflict == MergeConflict(
        "acme-be", "origin/acme-1-cache", ("src/cache.ts", "src/api.ts")
    )
    assert git.kinds()[-2:] == ["merge", "abort"]
    assert [r.repo for r in outcome.repos] == ["acme-be"]
    assert [t.task_id for t in outcome.repos[0].merged] == ["t1"]
    assert outcome.repos[0].head is None


def test_a_failed_fetch_is_a_note_and_local_refs_are_used() -> None:
    git = FakeGitWorkspace(offline=True)

    outcome = IntegrateRun(git, _host(**HOST)).integrate((BACK,))

    assert outcome.ok
    assert outcome.notes == ("acme-be: fetch failed, using local refs: could not resolve host",)


def test_cleanup_discards_every_worktree_and_reports_failures_as_notes() -> None:
    git = FakeGitWorkspace()

    notes = IntegrateRun(git, FakeGitHost()).cleanup((BACK, FRONT))

    assert notes == []
    assert git.ops == [
        ("discard", "/r/integ/acme-be", BRANCH),
        ("discard", "/r/integ/acme-fe", "-"),
    ]

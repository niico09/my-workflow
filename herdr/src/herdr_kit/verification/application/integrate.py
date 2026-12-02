"""``IntegrateRun``: build a run's integration worktrees and merge its tasks.

For each planned :class:`RepoIntegration`, in order: discard what an earlier attempt
left at that path, fetch ``origin`` (best effort: a failure is a note and the local
refs are used), add the worktree on ``integ/<run-id>`` from the base (detached for an
untouched repo), then merge every task with ``--no-ff``.

A task with a recorded PR is merged from that PR's head branch, fetched from
``origin``: herdr-flow delivers a large diff as a chain of stacked PRs and records the
top one, whose head contains every lower part. The head is never guessed: a PR that
cannot be read, or an open PR whose head cannot be fetched, refuses the integration.
The PR's state is checked before any fetch (a merged PR's branch may be gone): merged
into the base, it is skipped with a note (merge commit or squash alike); merged into
another branch, it is skipped only if the base contains its head commit, else refused;
closed unmerged, refused. A task without a PR merges its own branch.

The first conflict is aborted and stops the integration: nothing is ever resolved
automatically, and nothing is pushed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.verification.application.ports import GitHostError, GitWorkspaceError, PrState
from herdr_kit.verification.domain.integration import (
    IntegrationOutcome,
    IntegrationRefusal,
    MergeConflict,
    MergedTask,
    RepoResult,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from herdr_kit.verification.application.ports import GitHost, GitWorkspace, PrHead
    from herdr_kit.verification.domain.integration import DevRepo, RepoIntegration, TaskMerge


class _RefusedError(Exception):
    """A task's PR cannot be integrated (see :class:`IntegrationRefusal`)."""


class _AlreadyInBaseError(Exception):
    """A merged/closed PR whose head the base already contains: nothing to merge."""


class IntegrateRun:
    def __init__(self, git: GitWorkspace, host: GitHost) -> None:
        self._git = git
        self._host = host

    def integrate(self, integrations: Sequence[RepoIntegration]) -> IntegrationOutcome:
        """Raises :class:`GitWorkspaceError` for any git failure other than a conflict
        or a PR head that cannot be fetched (that one is a refusal)."""
        results: list[RepoResult] = []
        notes: list[str] = []
        for integration in integrations:
            repo = integration.repo
            self._git.discard(repo.checkout, integration.worktree, integration.branch)
            try:
                self._git.refresh(repo.checkout)
            except GitWorkspaceError as exc:
                notes.append(f"{repo.key}: fetch failed, using local refs: {exc}")
            start = self._git.start_point(repo.checkout, repo.base)
            self._git.add_worktree(repo.checkout, integration.worktree, start, integration.branch)
            merged: list[MergedTask] = []
            for merge in integration.merges:
                try:
                    task = self._resolve(repo, merge, start)
                except _AlreadyInBaseError as exc:
                    notes.append(str(exc))
                    continue
                except _RefusedError as exc:
                    results.append(_result(integration, merged, head=None))
                    refusal = IntegrationRefusal(repo.key, merge.task_id, merge.pr_url, str(exc))
                    return IntegrationOutcome(tuple(results), None, tuple(notes), refusal)
                result = self._git.merge(integration.worktree, task.ref)
                if not result.merged:
                    self._git.abort_merge(integration.worktree)
                    results.append(_result(integration, merged, head=None))
                    conflict = MergeConflict(repo.key, task.ref, result.conflicts)
                    return IntegrationOutcome(tuple(results), conflict, tuple(notes))
                merged.append(task)
            results.append(_result(integration, merged, self._git.head(integration.worktree)))
        return IntegrationOutcome(tuple(results), None, tuple(notes))

    def _resolve(self, repo: DevRepo, merge: TaskMerge, start: str) -> MergedTask:
        """The ref to merge for ``merge``: its PR's head fetched from ``origin``, or its
        own branch when it has no PR.

        Decided by the PR's state before anything is fetched: an open PR is fetched and
        merged; a merged one is skipped or refused by :meth:`_merged`; a closed one is
        refused.

        Raises:
            _RefusedError: the PR cannot be read, its open head cannot be fetched, it was
                closed unmerged, or merged elsewhere and its head is not in the base.
            _AlreadyInBaseError: the PR was merged into the base, or elsewhere and the
                base already contains its head commit.
        """
        if merge.pr_url is None:
            ref = self._git.branch_ref(repo.checkout, merge.branch)
            return MergedTask(merge.task_id, merge.branch, None, ref)
        url = merge.pr_url
        try:
            pr = self._host.pr_head(url)
        except GitHostError as exc:
            raise _RefusedError(f"could not read PR {url} of task {merge.task_id}: {exc}") from exc
        if pr.state is PrState.MERGED:
            raise self._merged(repo, merge, url, pr, start)
        if pr.state is PrState.CLOSED:
            raise _RefusedError(
                f"PR {url} of task {merge.task_id} was closed without being merged "
                f"(head {pr.head_ref})"
            )
        try:
            ref = self._git.fetch_branch(repo.checkout, pr.head_ref)
        except GitWorkspaceError as exc:
            raise _RefusedError(
                f"could not fetch {pr.head_ref} (head of PR {url}, task {merge.task_id}) "
                f"from origin: {exc}"
            ) from exc
        return MergedTask(merge.task_id, merge.branch, url, ref, pr.head_ref)

    def _merged(
        self, repo: DevRepo, merge: TaskMerge, url: str, pr: PrHead, start: str
    ) -> _AlreadyInBaseError | _RefusedError:
        """What to do with a merged PR, decided without fetching its head (GitHub may
        have deleted the branch): merged into the base, its content is there (merge
        commit or squash); merged into another branch (a lower part of a stack), only
        if the base contains its head commit."""
        skipped = f"{repo.key}: task {merge.task_id} skipped: PR {url}"
        if pr.base_ref == repo.base:
            return _AlreadyInBaseError(f"{skipped} is already merged into {repo.base}")
        head = f"its head {pr.head_ref} ({pr.head_oid})"
        if self._git.contains(repo.checkout, start, pr.head_oid):
            return _AlreadyInBaseError(
                f"{skipped} was merged into {pr.base_ref} and {repo.base} already contains {head}"
            )
        return _RefusedError(
            f"PR {url} of task {merge.task_id} was merged into {pr.base_ref}, not "
            f"{repo.base}, and {repo.base} does not contain {head}"
        )

    def cleanup(self, integrations: Sequence[RepoIntegration]) -> list[str]:
        """Remove every integration worktree and local ``integ/*`` branch; failures are
        returned as notes (cleanup never hides the run's own outcome)."""
        notes: list[str] = []
        for integration in integrations:
            try:
                self._git.discard(
                    integration.repo.checkout, integration.worktree, integration.branch
                )
            except GitWorkspaceError as exc:
                notes.append(f"{integration.repo.key}: cleanup failed: {exc}")
        return notes


def _result(integration: RepoIntegration, merged: list[MergedTask], head: str | None) -> RepoResult:
    return RepoResult(
        repo=integration.repo.key,
        worktree=integration.worktree,
        base=integration.repo.base,
        branch=integration.branch,
        merged=tuple(merged),
        head=head,
    )

"""``VerifyRun``: integrate a run whose every task has an open PR, then prove it works.

``INTEGRATING`` (or a finished run, reopened with ``REVERIFY``):

1. build the integration worktrees and merge every task (from its PR's head, the top
   of a stacked chain, fetched from ``origin``); a conflict or a PR that cannot be
   integrated fails the run there (nothing auto-resolved, nothing pushed); the ref
   merged for each task is journaled (``integration_ref``);
2. ``VERIFYING``: install each worktree's locked dependencies; let the (sandboxed)
   agent draft the E2E test with no env file present and no stack up; install the
   allowlisted env files; bring the QA stack up against the worktrees (skipped without
   QA harness); run the test deterministically unless the stack failed; on a failed run,
   remove the env files, give the agent one repair round (failure output redacted),
   install them again and run once more; always tear the stack down and remove the env
   files, even on a crash or an interrupt; redact every text kept as evidence. After
   each agent step the guard checks the agent's changes on the host: a rejection
   restores the worktree and fails the verification before any env file is (re)installed
   or anything runs;
3. write ``report.md`` (redacted), optionally comment each PR (``comment_prs``), notify
   the owner, remove the worktrees unless ``keep_integ``, and end ``DONE`` or ``FAILED``.

The deterministic run's exit code is the only verdict. Every phase change is persisted
and journaled; a failure leaves the run ``FAILED`` with its reason, and ``REVERIFY``
runs all of it again.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from herdr_kit.orchestration.domain.journal import JournalEntry, agent_call_detail
from herdr_kit.orchestration.domain.run import REVERIFIABLE, RunEvent, RunPhase
from herdr_kit.shared.ports.herdr import HerdrError
from herdr_kit.verification.application.env import EnvSession
from herdr_kit.verification.application.ports import (
    DependencyError,
    EnvFilesError,
    GitHostError,
    GitWorkspaceError,
)
from herdr_kit.verification.domain.e2e import E2eVerdict
from herdr_kit.verification.domain.env import EnvPlanError, plan_env_files
from herdr_kit.verification.domain.integration import IntegrationPlanError, plan_integration
from herdr_kit.verification.domain.report import (
    PullRequest,
    Verdict,
    VerificationReport,
    guard_summary,
    pr_comment,
    render_report,
)
from herdr_kit.verification.domain.secrets import redact
from herdr_kit.verification.domain.stack import StackStatus

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from herdr_kit.flow.domain.copy_files import EnvCopy
    from herdr_kit.orchestration.domain.run import RunState
    from herdr_kit.planning.domain.plan import Plan
    from herdr_kit.shared.ports.agent_runner import AgentCall
    from herdr_kit.shared.ports.clock import WallClock
    from herdr_kit.shared.ports.herdr import Notifier
    from herdr_kit.verification.application.e2e import E2eDraft, RunE2e
    from herdr_kit.verification.application.integrate import IntegrateRun
    from herdr_kit.verification.application.ports import (
        DependencyInstaller,
        EnvFiles,
        Evidence,
        GitHost,
        RunRecords,
    )
    from herdr_kit.verification.application.stack import RunStack
    from herdr_kit.verification.domain.e2e import E2eOutcome
    from herdr_kit.verification.domain.integration import (
        DevRepo,
        IntegrationOutcome,
        RepoIntegration,
    )
    from herdr_kit.verification.domain.stack import QaTarget, StackOutcome

_log = logging.getLogger(__name__)
VERIFIABLE = frozenset({RunPhase.INTEGRATING, RunPhase.VERIFYING}) | REVERIFIABLE
_STEP_FAILURES = (
    IntegrationPlanError,
    EnvPlanError,
    EnvFilesError,
    GitWorkspaceError,
    DependencyError,
    OSError,
)


@dataclass(frozen=True, slots=True)
class VerifySettings:
    repos: Sequence[DevRepo]
    """Every development repo of the parent (touched or not)."""
    qa: QaTarget | None = None
    qa_contract: str | None = None
    """The QA harness's tester contract, for the E2E brief."""
    keep_integ: bool = False
    comment_prs: bool = False
    env_files: tuple[EnvCopy, ...] = ()
    """The parent's allowlist (``verification.copy_files``): present only while the stack
    and the deterministic E2E run need them, never while the agent works."""


@dataclass(frozen=True, slots=True)
class VerificationSteps:
    integrate: IntegrateRun
    dependencies: DependencyInstaller
    stack: RunStack
    e2e: RunE2e
    env: EnvFiles


@dataclass
class _Progress:
    """What the verification found so far (the report is built from it)."""

    integration: IntegrationOutcome | None = None
    stack: StackOutcome | None = None
    e2e: E2eOutcome | None = None
    e2e_first: E2eOutcome | None = None
    """The first deterministic run (``None``: the draft was blocked or the stack failed)."""
    e2e_repair: E2eOutcome | None = None
    """The run after the repair round, or what blocked the round (guard, sandbox)."""
    repair_attempted: bool = False
    notes: list[str] = field(default_factory=list[str])
    error: str | None = None
    env_files: tuple[str, ...] = ()
    secrets: frozenset[str] = frozenset()


class VerifyRun:
    def __init__(  # noqa: PLR0913 (ports and settings of one use case)
        self,
        records: RunRecords,
        steps: VerificationSteps,
        *,
        evidence: Callable[[str], Evidence],
        host: GitHost,
        notifier: Notifier,
        wall: WallClock,
        settings: VerifySettings,
    ) -> None:
        self._records = records
        self._steps = steps
        self._evidence = evidence
        self._host = host
        self._notifier = notifier
        self._wall = wall
        self._settings = settings

    def run(self, state: RunState) -> RunState:
        """Verify ``state`` and return it ``DONE`` or ``FAILED``.

        Raises:
            ValueError: the run is not integrating, verifying or finished, or has no plan.
            IllegalTransition: a finished run has a task without open PR.
        """
        if state.phase not in VERIFIABLE:
            raise ValueError(f"run {state.run_id} is {state.phase.value}: nothing to verify")
        plan = self._records.load_plan(state.run_id)
        if plan is None:
            raise ValueError(f"run {state.run_id} has no plan to verify")
        if state.phase in REVERIFIABLE:
            state = self._save(self._transition(state, RunEvent.REVERIFY, reverify=True))
        run_dir = str(self._records.run_dir(state.run_id))
        evidence = self._evidence(run_dir)
        evidence.clear()
        self._journal(state, "verification_started", {"run_dir": run_dir})
        progress = _Progress()
        integrations = ()
        try:
            integrations = plan_integration(plan, state, run_dir, self._settings.repos)
            progress.integration = self._steps.integrate.integrate(integrations)
            progress.notes += progress.integration.notes
            self._journal_refs(state, progress.integration)
            if not progress.integration.ok:
                self._journal_integration_failure(state, progress.integration)
            if progress.integration.ok:
                state = self._verifying(state)
                self._exercise(plan, state, progress, integrations, evidence)
        except _STEP_FAILURES as exc:
            progress.error = str(exc)
            if progress.integration is None:  # it failed before or inside the integration
                self._journal(state, "integration_failed", {"cause": "error", "detail": str(exc)})
        finally:
            if not self._settings.keep_integ:
                progress.notes += self._steps.integrate.cleanup(integrations)
        return self._finish(state, plan, progress, evidence)

    # -- steps --------------------------------------------------------------- #

    def _journal_refs(self, state: RunState, integration: IntegrationOutcome) -> None:
        """Record, per task, the ref integration merged (``show`` lists them)."""
        for task in integration.merged:
            detail = {
                "task": task.task_id,
                "pr": task.pr_url or "-",
                "ref": task.ref,
                "stack_top": "yes" if task.stack_top else "no",
            }
            self._journal(state, "integration_ref", detail)

    def _journal_integration_failure(self, state: RunState, outcome: IntegrationOutcome) -> None:
        """Why integration stopped: the conflicting merge or the refused task's PR."""
        detail: dict[str, str]
        if outcome.conflict is not None:
            conflict = outcome.conflict
            detail = {"cause": "conflict", "repo": conflict.repo, "branch": conflict.branch}
            detail["files"] = ", ".join(conflict.files)
        elif outcome.refusal is not None:
            refusal = outcome.refusal
            detail = {"cause": "refused", "repo": refusal.repo, "task": refusal.task_id}
            detail["pr"] = refusal.pr_url or "-"
            detail["detail"] = refusal.reason
        else:
            return
        self._journal(state, "integration_failed", detail)

    def _journal_calls(self, state: RunState, calls: Sequence[AgentCall]) -> None:
        for call in calls:
            self._journal(
                state,
                "agent_call",
                agent_call_detail(call.role, call.result, self._steps.e2e.harness_id),
            )

    def _verifying(self, state: RunState) -> RunState:
        if state.phase is RunPhase.INTEGRATING:
            return self._save(self._transition(state, RunEvent.INTEGRATED))
        return state

    def _exercise(
        self,
        plan: Plan,
        state: RunState,
        progress: _Progress,
        integrations: tuple[RepoIntegration, ...],
        evidence: Evidence,
    ) -> None:
        integration = progress.integration
        if integration is None:
            return
        env = EnvSession(self._steps.env, plan_env_files(self._settings.env_files, integrations))
        for repo in integration.repos:
            log = evidence.path(f"deps/{repo.repo}.log")
            self._steps.dependencies.install(repo.worktree, log)
        draft = self._steps.e2e.draft(
            plan,
            state,
            front_worktree=self._front(integration),
            qa_contract=self._settings.qa_contract,
            evidence=evidence,
        )
        self._journal_calls(state, draft.calls)
        if draft.blocked is not None and draft.blocked.guard_rejected:
            progress.e2e = draft.blocked  # nothing the agent touched may run
            return
        try:
            env.install()
            if env.paths:
                progress.env_files = env.paths
                self._journal(state, "env_files", {"installed": ", ".join(env.paths)})
            self._with_stack(state, progress, draft, env, evidence)
        finally:
            progress.notes += env.remove()
            progress.secrets = env.secrets
            evidence.rewrite_texts(env.redact)

    def _with_stack(
        self,
        state: RunState,
        progress: _Progress,
        draft: E2eDraft,
        env: EnvSession,
        evidence: Evidence,
    ) -> None:
        integration = progress.integration
        if integration is None:
            return
        session = self._steps.stack.up(
            self._settings.qa,
            repos=self._settings.repos,
            integration=integration,
            run_dir=str(self._records.run_dir(state.run_id)),
            project=f"herdr-{state.run_id}",
            evidence=evidence,
        )
        try:
            progress.stack = session.outcome
            if session.outcome.status is not StackStatus.FAILED:
                progress.e2e = self._judge(state, progress, draft, env, evidence)
        finally:
            progress.notes += self._steps.stack.down(
                session, evidence, keep=self._settings.keep_integ
            )

    def _judge(
        self,
        state: RunState,
        progress: _Progress,
        draft: E2eDraft,
        env: EnvSession,
        evidence: Evidence,
    ) -> E2eOutcome:
        """The deterministic run, and after a failed one, one repair round without env
        files and a second run. The runner's exit code is the verdict."""
        e2e = self._steps.e2e
        outcome = progress.e2e_first = e2e.judge(draft, evidence)
        if outcome.verdict is not E2eVerdict.FAILED or outcome.exit_code is None:
            return outcome
        notes = env.remove()
        if notes:
            raise EnvFilesError("; ".join(notes))  # never let the agent run beside them
        repaired = e2e.repair(draft, outcome, evidence, redact=env.redact)
        progress.repair_attempted = True
        self._journal_calls(state, repaired.calls[len(draft.calls) :])
        if repaired.blocked is not None:
            progress.e2e_repair = repaired.blocked
            return repaired.blocked  # nothing to run: the env files stay out
        env.install()
        progress.e2e_repair = e2e.judge(repaired, evidence)
        return progress.e2e_repair

    def _front(self, integration: IntegrationOutcome) -> str | None:
        front = next((r for r in self._settings.repos if r.e2e), None)
        return integration.worktree(front.key) if front else None

    def _finish(
        self, state: RunState, plan: Plan, progress: _Progress, evidence: Evidence
    ) -> RunState:
        report = self._report(state, plan, progress, evidence)
        if self._settings.comment_prs:
            progress.notes += self._comment(report, progress.secrets)
            report = self._report(state, plan, progress, evidence)
        text = redact(render_report(report), progress.secrets)
        path = self._records.write_report(state.run_id, text)
        passed = report.verdict is Verdict.PASSED
        summary = redact(report.summary, progress.secrets)
        state = state.with_error(None if passed else summary, self._wall.now())
        if progress.e2e is not None:
            self._journal(state, "e2e_result", _e2e_result(progress, progress.e2e))
        if progress.e2e is not None and progress.e2e.guards:
            self._journal(state, "guard", guard_summary(progress.e2e.guards))
        state = self._transition(state, RunEvent.VERIFIED if passed else RunEvent.FAILED)
        self._journal(state, "verification", {"verdict": report.verdict, "report": path})
        title = f"herdr-orq: run {state.run_id} verification {report.verdict.value}"
        self._notify(title, f"{summary}\n{path}")
        return self._save(state)

    def _report(
        self, state: RunState, plan: Plan, progress: _Progress, evidence: Evidence
    ) -> VerificationReport:
        prs = tuple(
            PullRequest(
                t.id,
                t.repo,
                t.branch,
                state.tasks[t.id].base if t.id in state.tasks else None,
                state.tasks[t.id].pr_url if t.id in state.tasks else None,
            )
            for t in plan.tasks
        )
        return VerificationReport(
            run_id=str(state.run_id),
            task=state.task,
            scope=plan.scope,
            parent=state.parent,
            generated_at=self._wall.now().isoformat(),
            prs=prs,
            integration=progress.integration,
            stack=progress.stack,
            e2e=progress.e2e,
            evidence=evidence.files(),
            notes=tuple(progress.notes),
            error=progress.error,
            env_files=progress.env_files,
        )

    def _comment(self, report: VerificationReport, secrets: frozenset[str]) -> list[str]:
        notes: list[str] = []
        body = redact(pr_comment(report), secrets)
        for url in dict.fromkeys(p.url for p in report.prs if p.url):
            try:
                self._host.comment(url, body)
            except GitHostError as exc:
                notes.append(f"could not comment on {url}: {exc}")
        return notes

    # -- persistence and side channels ---------------------------------------- #

    def _transition(self, state: RunState, event: RunEvent, *, reverify: bool = False) -> RunState:
        now = self._wall.now()
        advanced = state.reverify(now) if reverify else state.advance(event, now)
        self._journal(state, "transition", {"from": state.phase, "to": advanced.phase})
        return advanced

    def _journal(self, state: RunState, kind: str, detail: dict[str, str]) -> None:
        entry = JournalEntry(self._wall.now().isoformat(), kind, detail)
        self._records.append_event(state.run_id, entry)

    def _save(self, state: RunState) -> RunState:
        self._records.save(state)
        return state

    def _notify(self, title: str, body: str) -> None:
        try:
            self._notifier.notify(title, body)
        except (HerdrError, OSError) as exc:
            _log.warning("herdr-orq: could not notify %r: %s", title, exc)


def _e2e_result(progress: _Progress, final: E2eOutcome) -> dict[str, str]:
    """The journal detail of how the E2E test fared, attempt by attempt.

    ``first_run``: the deterministic run's verdict, or ``not_run`` (the guard rejected the
    draft). ``repair``: ``not_needed`` after a pass, ``not_run`` when no round was given
    (nothing failed with an exit code), ``blocked`` when the round could not run (guard
    rejection, sandbox), otherwise the verdict of the run after the repair. ``final`` is
    the verdict the report carries.
    """
    first, repair = progress.e2e_first, progress.e2e_repair
    detail = {"first_run": first.verdict.value if first else "not_run"}
    if first is not None and first.exit_code is not None:
        detail["first_exit_code"] = str(first.exit_code)
    if not progress.repair_attempted:
        passed_first = first is not None and first.verdict is E2eVerdict.PASSED
        detail["repair"] = "not_needed" if passed_first else "not_run"
    elif repair is not None and repair.exit_code is not None:
        detail["repair"] = repair.verdict.value
        detail["repair_exit_code"] = str(repair.exit_code)
    else:
        detail["repair"] = "blocked"
    detail["final"] = final.verdict.value
    return detail

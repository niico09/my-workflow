"""The verification report (``runs/<id>/report.md``) and the short PR comment.

The report follows the shape of the QA harness's findings template (header, summary
table, confirmed findings, suspected findings, each finding with context, reproduction
steps, expected vs observed, evidence, suspected component and whether it is
confirmed), preceded by what the run delivered: its PRs, the integration, the stack,
the E2E verdict and an index of the evidence. Findings are derived from facts only
(a conflict, a stack that did not come up, a guard that rejected the agent's changes,
a failing E2E run, an agent that did not finish), never from an agent's claims.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from herdr_kit.verification.domain.e2e import E2eVerdict
from herdr_kit.verification.domain.stack import StackStatus

if TYPE_CHECKING:
    from collections.abc import Sequence

    from herdr_kit.verification.domain.e2e import E2eOutcome
    from herdr_kit.verification.domain.guard import GuardOutcome
    from herdr_kit.verification.domain.integration import (
        IntegrationOutcome,
        IntegrationRefusal,
    )
    from herdr_kit.verification.domain.stack import StackOutcome

REPORT_FILE = "report.md"
SNIPPET_CHARS = 120
GUARD_TITLE = "the guard rejected the E2E agent's changes"


class Verdict(StrEnum):
    PASSED = "passed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class PullRequest:
    task_id: str
    repo: str
    branch: str
    base: str | None
    url: str | None


@dataclass(frozen=True, slots=True)
class Finding:
    severity: str
    flow: str
    repo: str
    title: str
    context: str
    steps: tuple[str, ...]
    expected: str
    observed: str
    evidence: tuple[str, ...]
    component: str
    confirmed: bool


@dataclass(frozen=True, slots=True)
class VerificationReport:
    run_id: str
    task: str
    scope: str
    parent: str
    generated_at: str
    prs: tuple[PullRequest, ...]
    integration: IntegrationOutcome | None = None
    stack: StackOutcome | None = None
    e2e: E2eOutcome | None = None
    evidence: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    error: str | None = None
    """A failure outside the steps' own outcomes (git, dependencies, I/O)."""
    env_files: tuple[str, ...] = ()
    """Allowlisted env files installed for the stack and the E2E run (paths only)."""

    @property
    def verdict(self) -> Verdict:
        failed = (
            self.error is not None
            or self.integration is None
            or not self.integration.ok
            or (self.stack is not None and self.stack.status is StackStatus.FAILED)
            or self.e2e is None
            or self.e2e.verdict is E2eVerdict.FAILED
        )
        return Verdict.FAILED if failed else Verdict.PASSED

    @property
    def summary(self) -> str:
        """One line: the verdict and the first reason it is not a pass."""
        if self.verdict is Verdict.PASSED:
            e2e = self.e2e.verdict.value if self.e2e else "-"
            return f"verification passed (E2E {e2e})"
        reason = next((f.title for f in findings(self) if f.confirmed), self.error)
        return f"verification failed: {reason or 'not completed'}"


def findings(report: VerificationReport) -> tuple[Finding, ...]:
    """Confirmed findings first, then suspected ones."""
    found: list[Finding] = []
    integration, stack, e2e = report.integration, report.stack, report.e2e
    if integration is not None and integration.conflict is not None:
        conflict = integration.conflict
        found.append(
            Finding(
                severity="P1",
                flow="integration",
                repo=conflict.repo,
                title=f"merge conflict integrating {conflict.branch} into {conflict.repo}",
                context=f"local integration branch of run {report.run_id}, never pushed",
                steps=(
                    f"merge the earlier task branches of {conflict.repo} on its base",
                    f"git merge --no-ff {conflict.branch}",
                ),
                expected="the task branches merge cleanly",
                observed="conflicts in " + ", ".join(conflict.files or ("(unknown files)",)),
                evidence=conflict.files,
                component=f"{conflict.repo}: branches developed in parallel",
                confirmed=True,
            )
        )
    if integration is not None and integration.refusal is not None:
        found.append(_refusal_finding(report, integration.refusal))
    if stack is not None and stack.status is StackStatus.FAILED:
        found.append(
            Finding(
                severity="P1",
                flow="stack",
                repo="qa",
                title="the QA stack did not come up",
                context="QA harness worktree pointed at the integration worktrees",
                steps=("bring the client's stack up from the harness",),
                expected="the harness reports the stack ready",
                observed=stack.detail,
                evidence=tuple(p for p in (stack.log, "stack/logs") if p),
                component="stack: services, bootstrap steps or a busy port",
                confirmed=True,
            )
        )
    if e2e is not None and e2e.guard_rejected:
        found.append(_guard_finding(e2e))
    elif e2e is not None and e2e.verdict is E2eVerdict.FAILED:
        where = "e2e/repair" if e2e.repaired else "e2e"
        found.append(
            Finding(
                severity="P1",
                flow="e2e",
                repo="front",
                title=f"E2E {e2e.test_file or 'test'} failed",
                context="headless E2E run started by herdr-orq after the agent finished",
                steps=(e2e.command or "run the E2E test file",),
                expected="the runner exits 0",
                observed=e2e.detail,
                evidence=(f"{where}/run.log", f"{where}/output", f"{where}/agent.md"),
                component=f"frontend or backend (see the trace pages under {where}/output)",
                confirmed=True,
            )
        )
    if e2e is not None and e2e.agent_note:
        found.append(
            Finding(
                severity="P3",
                flow="e2e",
                repo="front",
                title="the E2E agent did not finish",
                context="pi with full tools, sandboxed in the front's integration worktree",
                steps=("let the agent write the test",),
                expected="the agent reports back",
                observed=e2e.agent_note,
                evidence=("e2e/agent.md",),
                component="E2E agent (backend quota, timeout or crash)",
                confirmed=False,
            )
        )
    return tuple(sorted(found, key=lambda f: not f.confirmed))


def _refusal_finding(report: VerificationReport, refusal: IntegrationRefusal) -> Finding:
    pr = refusal.pr_url or "-"
    return Finding(
        severity="P1",
        flow="integration",
        repo=refusal.repo,
        title=f"task {refusal.task_id} could not be integrated: {refusal.reason}",
        context=f"local integration branch of run {report.run_id}, never pushed",
        steps=(
            f"gh pr view {pr} --json headRefName,baseRefName,state",
            "git fetch origin <headRefName>",
        ),
        expected="the PR is open and its head branch can be fetched from origin",
        observed=refusal.reason,
        evidence=(pr,),
        component=f"{refusal.repo}: delivery of task {refusal.task_id}",
        confirmed=True,
    )


def _guard_finding(e2e: E2eOutcome) -> Finding:
    rejected = [g for g in e2e.guards if not g.passed]
    rules = sorted({f.rule for g in rejected for f in g.findings})
    where = "e2e/repair" if e2e.repaired else "e2e"
    kept = (e2e.test_file or "").rsplit("/", 1)[-1]
    return Finding(
        severity="P1",
        flow="guard",
        repo="front",
        title=GUARD_TITLE,
        context="host-side check of the sandboxed agent's changes, before env files or any run",
        steps=(f"let the agent write {e2e.test_file or 'the test'}", "check scope and content"),
        expected="only the run's test file changed, importing and touching what an E2E test needs",
        observed="rules broken: " + ", ".join(rules) + " (see Guard)",
        evidence=tuple(p for p in (f"{where}/agent.md", f"{where}/{kept}" if kept else "") if p),
        component="E2E agent (its test was reverted and never run)",
        confirmed=True,
    )


def guard_summary(guards: Sequence[GuardOutcome]) -> dict[str, str]:
    """The journal entry of a verification's guard checks (read by ``show``)."""
    rounds: list[str] = []
    for guard in guards:
        count = len(guard.findings)
        found = f" ({count} finding{'s' if count != 1 else ''})" if count else ""
        rounds.append(f"{guard.round} {guard.verdict.value}{found}")
    verdict = "rejected" if any(not g.passed for g in guards) else "passed"
    return {"verdict": verdict, "rounds": "; ".join(rounds)}


def render_report(report: VerificationReport) -> str:
    found = findings(report)
    lines = [
        f"# QA Run — {report.run_id}",
        "",
        f"- Date: {report.generated_at}",
        f"- Project: {report.parent}",
        f"- Verdict: **{report.verdict.value.upper()}** — {report.summary}",
        "",
        "## Run",
        "",
        f"- Task: {_one_line(report.task)}",
        f"- Scope: {_one_line(report.scope)}",
        "",
        *_prs(report),
        *_integration(report),
        *_stack(report),
        *_e2e(report),
        *_guard(report),
        "## Env files",
        "",
        *(
            [
                f"- `{path}` (installed for the stack and the E2E run, then removed)"
                for path in report.env_files
            ]
            or ["- none"]
        ),
        "",
        "## Evidence",
        "",
        *([f"- `evidence/{name}`" for name in report.evidence] or ["- none"]),
        "",
        "## Summary",
        "",
        "| ID  | Severity | Role | Flow | Repo | Title |",
        "| --- | -------- | ---- | ---- | ---- | ----- |",
        *(
            f"| F-{i:02d} | {f.severity} | - | {f.flow} | {f.repo} | {f.title} |"
            for i, f in enumerate(found, 1)
        ),
        "",
        "## Findings — Confirmed",
        "",
        *_findings(found, confirmed=True),
        "## Findings — Suspected (needs reproduction)",
        "",
        *_findings(found, confirmed=False),
    ]
    if report.notes or report.error:
        lines += ["## Notes", ""]
        lines += [f"- error: {report.error}"] if report.error else []
        lines += [f"- {note}" for note in report.notes]
        lines.append("")
    return "\n".join(lines)


def pr_comment(report: VerificationReport) -> str:
    """A short, path-free summary for each PR of the run."""
    lines = [f"**herdr-orq verification of run `{report.run_id}`: {report.verdict.value}**", ""]
    if report.integration is not None:
        lines.append(
            "- integration: merged cleanly"
            if report.integration.ok
            else f"- integration: {findings(report)[0].title}"
        )
    if report.stack is not None:
        lines.append(f"- stack: {report.stack.status.value}")
    if report.e2e is not None:
        code = f" (exit {report.e2e.exit_code})" if report.e2e.exit_code is not None else ""
        lines.append(f"- E2E: {report.e2e.verdict.value}{code}")
        if report.e2e.guards:
            lines.append(f"- guard: {guard_summary(report.e2e.guards)['verdict']}")
    if report.error:
        lines.append(f"- error: {_one_line(report.error)}")
    lines += ["", "The full report and its evidence stay with the run on the owner's machine."]
    return "\n".join(lines) + "\n"


def _prs(report: VerificationReport) -> list[str]:
    lines = [
        "## Pull requests",
        "",
        "| Task | Repo | Branch | Base | PR |",
        "| ---- | ---- | ------ | ---- | -- |",
    ]
    lines += [
        f"| {p.task_id} | {p.repo} | {p.branch} | {p.base or '-'} | {p.url or '-'} |"
        for p in report.prs
    ]
    return [*lines, ""]


def _integration(report: VerificationReport) -> list[str]:
    lines = ["## Integration", ""]
    if report.integration is None:
        return [*lines, "- not reached", ""]
    lines += [
        "| Repo | Integration branch | Base | Merged | Head |",
        "| ---- | ------------------ | ---- | ------ | ---- |",
    ]
    for repo in report.integration.repos:
        merged = ", ".join(t.ref for t in repo.merged) or "-"
        head = repo.head[:12] if repo.head else "-"
        branch = repo.branch or "(detached at base)"
        lines.append(f"| {repo.repo} | {branch} | {repo.base} | {merged} | {head} |")
    tasks = report.integration.merged
    if tasks:
        lines += [
            "",
            "| Task | PR | Integration ref | Stack top |",
            "| ---- | -- | --------------- | --------- |",
        ]
        lines += [
            f"| {t.task_id} | {t.pr_url or '-'} | {t.ref} | {'yes' if t.stack_top else 'no'} |"
            for t in tasks
        ]
    conflict = report.integration.conflict
    if conflict is not None:
        files = ", ".join(conflict.files)
        lines += ["", f"- **conflict** merging `{conflict.branch}` into {conflict.repo}: {files}"]
    refusal = report.integration.refusal
    if refusal is not None:
        lines += ["", f"- **refused** task {refusal.task_id} ({refusal.repo}): {refusal.reason}"]
    lines += [f"- {note}" for note in report.integration.notes]
    return [*lines, ""]


def _stack(report: VerificationReport) -> list[str]:
    if report.stack is None:
        return ["## Stack", "", "- not reached", ""]
    log = f" (log: `evidence/{report.stack.log}`)" if report.stack.log else ""
    return ["## Stack", "", f"- {report.stack.status.value}: {report.stack.detail}{log}", ""]


def _e2e(report: VerificationReport) -> list[str]:
    e2e = report.e2e
    if e2e is None:
        return ["## E2E", "", "- not run", ""]
    lines = ["## E2E", "", f"- verdict: **{e2e.verdict.value}** — {e2e.detail}"]
    if e2e.test_file:
        lines.append(f"- test: `{e2e.test_file}`")
    if e2e.command:
        lines.append(f"- command: `{e2e.command}`")
    if e2e.agent_note:
        lines.append(f"- agent: {e2e.agent_note}")
    if e2e.verdict is not E2eVerdict.SKIPPED:
        lines.append(f"- repair round: {'used' if e2e.repaired else 'not used'}")
    return [*lines, ""]


def _guard(report: VerificationReport) -> list[str]:
    """Each guard check; a rejection lists rule, file, line and a shortened snippet."""
    guards = report.e2e.guards if report.e2e is not None else ()
    if not guards:
        return ["## Guard", "", "- not run", ""]
    lines = ["## Guard", ""]
    lines += [f"- {g.round}: **{g.verdict.value}**" for g in guards]
    lines += [f"- {g.round}: {note}" for g in guards for note in g.notes]
    rejected = [(g.round, f) for g in guards for f in g.findings]
    if rejected:
        lines += [
            "",
            "| Round | Rule | File | Line | Snippet |",
            "| ----- | ---- | ---- | ---- | ------- |",
        ]
        lines += [
            f"| {round_} | {f.rule} | `{_cell(f.file)}` | {f.line or '-'} | {_cell(f.snippet)} |"
            for round_, f in rejected
        ]
    return [*lines, ""]


def _cell(text: str) -> str:
    """Agent-written text, safe in one table cell: one line, no pipes or backticks."""
    flat = _one_line(text).replace("|", "/").replace("`", "'")
    return flat if len(flat) <= SNIPPET_CHARS else flat[: SNIPPET_CHARS - 1] + "…"


def _findings(found: tuple[Finding, ...], *, confirmed: bool) -> list[str]:
    lines: list[str] = []
    for index, finding in enumerate(found, 1):
        if finding.confirmed is not confirmed:
            continue
        evidence = ", ".join(f"`{e}`" for e in finding.evidence) or "-"
        lines += [
            f"## F-{index:02d} [{finding.severity}] {finding.title}",
            "",
            f"- **Context:** {finding.context}",
            "- **Reproduction steps:**",
            *(f"  {n}. {step}" for n, step in enumerate(finding.steps, 1)),
            f"- **Expected vs observed:** expected {finding.expected}; observed "
            f"{finding.observed}.",
            f"- **Evidence (artifacts):** {evidence}",
            f"- **Suspected component:** {finding.component}",
            f"- **Confirmed:** {'yes' if finding.confirmed else 'no'}",
            "",
        ]
    return lines or ["None.", ""]


def _one_line(text: str) -> str:
    return " ".join(text.split())

"""``RunE2e``: one E2E test for the run's change, written by an agent, judged by a run.

1. :meth:`RunE2e.draft`: the planner writes a focused brief (no tools) from the plan,
   the API contract, the acceptance criteria and the QA tester contract; the executor
   agent (pi, full tools, sandboxed by its runner) writes ``tests/<run slug>.e2e.ts``
   in the front's integration worktree. It cannot run the app: no stack is up and no
   env file is present; it may typecheck and lint. Its failure is only a note.
2. :meth:`RunE2e.judge`: herdr-orq runs that file itself with the E2E runner and takes
   the verdict from the exit code, never from the agent's report.
3. :meth:`RunE2e.repair`: once, after a failed run, the agent gets the runner's output
   (redacted by the caller) and fixes selectors and flow, never the assertions; the
   caller judges again.

After each agent step the guard (:class:`GuardE2eTest`) checks on the host what the
agent changed and what the test contains; a rejection restores the worktree and blocks
the draft, so the test never runs (no repair round follows a rejection).

Brief, agent reports, test file, runner output and artifacts go to the evidence folder
(the repair round's under ``e2e/repair/``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from herdr_kit.shared.ports.agent_runner import (
    AgentCall,
    AgentRequest,
    AgentRunnerError,
    AgentSandboxUnavailable,
    ToolPolicy,
)
from herdr_kit.verification.application.guard import rejection
from herdr_kit.verification.application.ports import E2eRunError, GuardError
from herdr_kit.verification.application.prompts import (
    VERIFICATION_TEMPLATES,
    brief_prompt,
    e2e_agent_prompt,
    e2e_repair_prompt,
)
from herdr_kit.verification.domain.e2e import (
    OUTPUT_ROOT,
    E2eOutcome,
    E2eVerdict,
    e2e_test_path,
    output_dir,
    run_slug,
)
from herdr_kit.verification.domain.guard import DRAFT, REPAIR, GuardOutcome

if TYPE_CHECKING:
    from collections.abc import Callable

    from herdr_kit.harness.domain.harness import Harness
    from herdr_kit.orchestration.domain.run import RunState
    from herdr_kit.planning.domain.plan import Plan
    from herdr_kit.shared.ports.agent_runner import AgentRunner
    from herdr_kit.verification.application.guard import GuardE2eTest
    from herdr_kit.verification.application.ports import E2eExecutor, Evidence

NO_FRONT = "no frontend repo with an E2E runner in the parent: nothing to drive"
BRIEF = "e2e/brief.md"
FIRST, REPAIR_DIR = "e2e", "e2e/repair"
RUN_LOG_TAIL = 200
"""Lines of the failed run's output the repair round gets."""


@dataclass(frozen=True, slots=True)
class E2eDraft:
    """The test the agent drafted, or why there is nothing to judge (``blocked``)."""

    front: str
    test_file: str
    output: str
    command: str
    slug: str
    agent_note: str | None = None
    blocked: E2eOutcome | None = None
    repaired: bool = False
    guards: tuple[GuardOutcome, ...] = ()
    calls: tuple[AgentCall, ...] = ()
    """Every answered agent call so far (brief, draft, repair), for the caller to journal."""


class RunE2e:
    def __init__(  # noqa: PLR0913 (ports and settings of one use case)
        self,
        planner: AgentRunner,
        executor_agent: AgentRunner,
        runner: E2eExecutor,
        *,
        guard: GuardE2eTest,
        timeout_s: float,
        harness: Harness,
    ) -> None:
        """Raises :class:`HarnessError` when ``harness`` lacks a verification template."""
        harness.require(VERIFICATION_TEMPLATES)
        self._harness = harness
        self._planner = planner
        self._agent = executor_agent
        self._runner = runner
        self._guard = guard
        self._timeout_s = timeout_s

    @property
    def harness_id(self) -> str:
        """The id of the harness this step renders its prompts from."""
        return str(self._harness.id)

    def draft(
        self,
        plan: Plan,
        state: RunState,
        *,
        front_worktree: str | None,
        qa_contract: str | None,
        evidence: Evidence,
    ) -> E2eDraft:
        test_file, output = e2e_test_path(state.run_id), output_dir(state.run_id)
        draft = E2eDraft(front_worktree or "", test_file, output, "", run_slug(state.run_id))
        if front_worktree is None:
            return replace(draft, blocked=E2eOutcome(E2eVerdict.SKIPPED, NO_FRONT))
        try:
            command = self._runner.command(front_worktree, test_file, output)
        except E2eRunError as exc:
            return replace(draft, blocked=_failed(draft, f"E2E runner: {exc}"))
        draft = replace(draft, command=command)
        try:
            answered = self._planner.run(
                AgentRequest(brief_prompt(plan, state, qa_contract, self._harness), front_worktree)
            )
        except AgentRunnerError as exc:
            return replace(draft, blocked=_failed(draft, f"E2E brief: {exc}"))
        brief = answered.text
        draft = replace(draft, calls=(AgentCall("e2e_brief", answered),))
        evidence.write_text(BRIEF, brief)
        prompt = e2e_agent_prompt(
            brief, state, test_file=test_file, command=command, harness=self._harness
        )
        return self._guarded_step(draft, prompt, evidence, round_=DRAFT)

    def judge(self, draft: E2eDraft, evidence: Evidence) -> E2eOutcome:
        """Run the drafted test; ``draft.blocked`` is returned as it is."""
        if draft.blocked is not None:
            return draft.blocked
        where = REPAIR_DIR if draft.repaired else FIRST
        try:
            code = self._runner.run(
                draft.front,
                draft.test_file,
                draft.output,
                timeout_s=self._timeout_s,
                log_file=evidence.path(f"{where}/run.log"),
            )
        except E2eRunError as exc:
            return _failed(draft, str(exc))
        evidence.copy_tree(_join(draft.front, draft.output), f"{where}/output")
        evidence.copy_tree(_join(draft.front, f"{OUTPUT_ROOT}/logs"), f"{where}/app-logs")
        verdict = E2eVerdict.PASSED if code == 0 else E2eVerdict.FAILED
        detail = f"{draft.test_file}: runner exited {code}"
        if draft.repaired:
            detail += " after one repair round"
        return E2eOutcome(
            verdict,
            detail,
            code,
            draft.test_file,
            draft.command,
            draft.agent_note,
            draft.repaired,
            draft.guards,
        )

    def repair(
        self,
        draft: E2eDraft,
        failed: E2eOutcome,
        evidence: Evidence,
        *,
        redact: Callable[[str], str],
    ) -> E2eDraft:
        """One repair round on a failed run. ``redact`` scrubs the runner's output before
        the agent sees it. An unavailable sandbox blocks the draft."""
        log = evidence.read_text(f"{FIRST}/run.log") or failed.detail
        tail = "\n".join(log.splitlines()[-RUN_LOG_TAIL:])
        prompt = e2e_repair_prompt(
            test_file=draft.test_file,
            command=draft.command,
            failure=redact(tail),
            harness=self._harness,
        )
        return self._guarded_step(replace(draft, repaired=True), prompt, evidence, round_=REPAIR)

    def _guarded_step(
        self, draft: E2eDraft, prompt: str, evidence: Evidence, *, round_: str
    ) -> E2eDraft:
        """One agent step between two guard snapshots; blocked on a sandbox that cannot
        run, a guard rejection or a missing test file."""
        where = REPAIR_DIR if round_ == REPAIR else FIRST
        try:
            before = self._guard.before(draft.front, draft.test_file)
        except GuardError as exc:
            rejected = GuardOutcome(round_, (rejection(draft.test_file, exc),))
            return _rejected(replace(draft, guards=(*draft.guards, rejected)))
        try:
            note, calls = self._ask_agent(prompt, draft.front, evidence, where, round_)
        except AgentSandboxUnavailable as exc:
            return replace(draft, blocked=_failed(draft, str(exc), agent_note=str(exc)))
        if round_ == REPAIR:
            note = f"repair: {note}" if note else draft.agent_note
        kept = self._keep_test(draft, evidence, where)  # what the agent wrote, as evidence
        outcome = self._guard.check(draft.front, draft.test_file, before, round_=round_)
        draft = replace(
            draft,
            agent_note=note,
            guards=(*draft.guards, outcome),
            calls=(*draft.calls, *calls),
        )
        if not outcome.passed:
            return _rejected(draft)
        if kept is None:
            step = "the repair round" if round_ == REPAIR else "the E2E agent"
            return replace(draft, blocked=_failed(draft, f"{step} left no {draft.test_file}"))
        return draft

    def _ask_agent(
        self, prompt: str, worktree: str, evidence: Evidence, where: str, round_: str
    ) -> tuple[str | None, tuple[AgentCall, ...]]:
        """Let the agent work: its failure, if any, as a note, and its answered call (none
        when it failed). A sandbox that cannot run is not a note:
        :class:`AgentSandboxUnavailable` propagates."""
        try:
            answer = self._agent.run(AgentRequest(prompt, worktree, tools=ToolPolicy.FULL))
        except AgentSandboxUnavailable as exc:
            evidence.write_text(f"{where}/agent.md", f"E2E agent did not run: {exc}\n")
            raise
        except AgentRunnerError as exc:
            evidence.write_text(f"{where}/agent.md", f"E2E agent failed: {exc}\n")
            return str(exc), ()
        evidence.write_text(f"{where}/agent.md", answer.text)
        return None, (AgentCall(f"e2e_{round_}", answer),)

    @staticmethod
    def _keep_test(draft: E2eDraft, evidence: Evidence, where: str) -> str | None:
        return evidence.copy_file(
            _join(draft.front, draft.test_file), f"{where}/{draft.slug}.e2e.ts"
        )


def _failed(draft: E2eDraft, detail: str, *, agent_note: str | None = None) -> E2eOutcome:
    return E2eOutcome(
        E2eVerdict.FAILED,
        detail,
        None,
        draft.test_file,
        draft.command,
        agent_note or draft.agent_note,
        draft.repaired,
        draft.guards,
    )


def _rejected(draft: E2eDraft) -> E2eDraft:
    found = sum(len(g.findings) for g in draft.guards)
    detail = f"the guard rejected {draft.test_file} ({found} finding(s)); it was not run"
    return replace(draft, blocked=_failed(draft, detail))


def _join(root: str, relative: str) -> str:
    return str(PurePosixPath(root) / relative)

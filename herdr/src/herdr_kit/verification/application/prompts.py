"""Prompts of the verification step: the E2E brief (planner) and the E2E executor (pi).

Artifacts are in English; the brief and the test follow the language of the owner's
task, which is what the people reading them speak.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.planning.domain.validation import topological_order

if TYPE_CHECKING:
    from herdr_kit.orchestration.domain.run import RunState
    from herdr_kit.planning.domain.plan import Plan

BRIEF_MAX_LINES = 60


def brief_prompt(plan: Plan, state: RunState, qa_contract: str | None) -> str:
    """Ask the planner for a focused E2E brief of what this run changed."""
    sections = [
        "You write a focused end-to-end (E2E) test brief for one change that was just "
        "developed and integrated. An executor agent will turn it into one test file for "
        "the frontend's agentic E2E runner.",
        "Write the brief in the language of the owner's task below.",
        f"## Owner's task\n\n{state.task.strip()}",
        f"## Scope\n\n{plan.scope.strip()}",
    ]
    if plan.api_contract:
        sections.append(f"## API contract\n\n{plan.api_contract.strip()}")
    sections.append("## Tasks and acceptance criteria\n\n" + _tasks(plan))
    if qa_contract:
        sections.append(
            "## The team's QA tester contract\n\nFollow its evidence and role rules. Its "
            "ban on modifying files does not apply here: the executor writes one test "
            f"file.\n\n{qa_contract.strip()}"
        )
    sections.append(
        "## What to answer\n\nMarkdown only, at most "
        f"{BRIEF_MAX_LINES} lines:\n"
        "- the user flows to cover, only behavior this change adds or alters: role, "
        "starting route, steps, expected outcome of each step;\n"
        "- which seeded role each flow signs in as (by role name; never passwords);\n"
        "- what must be asserted, and what is out of scope."
    )
    return "\n\n".join(sections) + "\n"


def guard_rules(test_file: str) -> str:
    """What the host-side guard checks after the agent's step, stated up front."""
    return f"""## Rules (checked on the host after you finish; any breach gets the test rejected)

Your test later runs on the host. A guard checks it first; if it breaks any rule, \
your changes are reverted, nothing runs and the verification fails.

- Only `{test_file}` may change. Do not touch application code, `package.json`, lock \
files, `e2e.config.ts`, other tests or helpers; do not add, delete or link files.
- Import only from `e2e`, `@e2e-dev/*` and existing helpers inside `tests/` (relative \
paths). No `node:*` or other packages, no `import(...)`, no `require`.
- No access to the environment, files or network beyond the app under test: never \
use `process`, `globalThis`, `global`, `Buffer`, `module`, `__dirname`, `eval`, \
`Function`, `.constructor`, `Reflect`/`Proxy`, `fetch`, `XMLHttpRequest`, \
`WebSocket`, `EventSource` or `sendBeacon`.
- URLs are relative routes, or `http://localhost` / `http://127.0.0.1` with a port.
- No computed member access with a variable key (`obj[key]`): use `.nth(i)`, \
`.at(i)`, a `Map` or destructuring. No encoded strings (`atob`, `fromCharCode` on \
variables), no string arguments to timers, no string literal over 2 KiB.
"""


def e2e_agent_prompt(brief: str, state: RunState, *, test_file: str, command: str) -> str:
    """Ask the executor to write the test file, without the app to run it against."""
    return f"""You are the E2E executor of herdr-orq run {state.run_id}. You work in the \
frontend's integration worktree: a throwaway local checkout of the integrated change. \
Never commit, never push.

You cannot run the app: no stack is up, no env file is present and you run in a \
sandbox that sees only this worktree. Do not try to start the app, the backend or the \
E2E runner. herdr-orq runs your test itself afterwards (`{command}`), with the stack up.

Your job:
1. Write or adjust `{test_file}` so it covers the brief below, with the project's agentic \
E2E runner (`e2e`, configured in `e2e.config.ts`). Read the existing tests in `tests/` \
first and follow their conventions. Sign in with the credentials the config declares \
(`credentials.user(...)`); never put a password or any secret in the test.
2. Check it without the app: run the project's typecheck and lint on it when they exist \
(for example `npx tsc --noEmit`), and fix what they report.
3. Change nothing else: no application code, no config, no other test.

Test titles and agent goals follow the brief's language.

Screenshots are the visual evidence of the change, and a screenshot captures only the \
visible viewport. Before each one, scroll the element that proves the step into view \
(for example `await locator.scrollIntoView()`), so what the change added or altered is \
in the picture. The runner refuses every screenshot after a credential is filled \
(signing in by typing a password mid-test), for the rest of that test: take the \
screenshots of a flow before such a sign-in, and after it prove each step with \
assertions on what the screen shows.

Finish with a short report: what the test covers and what you checked.

{guard_rules(test_file)}
## Brief

{brief.strip()}
"""


def e2e_repair_prompt(*, test_file: str, command: str, failure: str) -> str:
    """Ask the executor to fix its test after a failed deterministic run (one round)."""
    return f"""herdr-orq ran your E2E test `{test_file}` with the app up (`{command}`) \
and it failed. This is your only repair round. You still cannot run the app, and env \
values in the output below are masked as `***`.

Fix selectors, waits and the flow of the test so it drives the app as the brief asks. \
Do not weaken assertions, do not delete checks, do not skip tests: if the app itself is \
wrong, leave the assertion failing and say so. Change nothing but `{test_file}`; you may \
typecheck and lint it.

Finish with a short report: what you changed, and every bug you believe the app has \
(expected vs observed, with the screen or step).

{guard_rules(test_file)}
## Output of the failed run (last lines)

```text
{failure.strip()}
```
"""


def _tasks(plan: Plan) -> str:
    lines: list[str] = []
    for task_id in topological_order(plan):
        task = plan.task(task_id)
        if task is None:
            continue
        lines.append(f"- {task.id} ({task.repo}): {task.title}")
        lines += [f"  - [ ] {criterion}" for criterion in task.acceptance]
    return "\n".join(lines)

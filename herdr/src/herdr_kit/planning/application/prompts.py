"""The prompts herdr-orq sends to the planner model.

Everything the planner needs is inline (repos, commands, context digests, document
summaries), so it can plan without exploring. Instructions are in English; the task
bodies it writes are in the owner's language.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from herdr_kit.planning.application.answer import answer_schema
from herdr_kit.planning.domain.naming import MAX_BRANCH
from herdr_kit.planning.domain.plan import MAX_TASKS
from herdr_kit.workspace.domain.docs import DocCategory

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from herdr_kit.planning.domain.targets import RepoTarget
    from herdr_kit.workspace.domain.manifest import DocEntry


@dataclass(frozen=True, slots=True)
class PlanningMaterial:
    task: str
    targets: Mapping[str, RepoTarget]
    digests: Mapping[str, str]
    """``repo key -> context digest``; repos without one are simply not given one."""
    docs: Sequence[DocEntry]
    branch_prefix: str
    explore: bool
    suffix_stem: str
    """What every task's agent suffix starts with (ticket number or run token)."""


def planning_prompt(material: PlanningMaterial) -> str:
    repos = "\n\n".join(
        _repo_section(t, material.digests.get(t.key), material.branch_prefix, material.suffix_stem)
        for t in material.targets.values()
    )
    docs = "\n".join(
        f"- `{d.path}` ({d.category.value}): {d.summary}"
        for d in material.docs
        if d.summary and d.category is not DocCategory.SECRET
    )
    explore = (
        "You may read files under the current directory (the parent of the repos) with "
        "read-only tools when the digests are not enough; never open secret-like files."
        if material.explore
        else "You have no tools: plan from the material below only."
    )
    prefix = (
        f"Every branch gets the prefix `{material.branch_prefix}` added for you: "
        "answer `branch_slug` without it."
        if material.branch_prefix
        else "Branches are used exactly as your `branch_slug`."
    )
    return f"""\
You are the planner of a multi-repo development run. Break the owner's task into a
small DAG of tasks. Each task becomes one git branch, one developer agent and one pull
request in one repository.

{explore}

<owner_task>
{material.task.strip()}
</owner_task>

<repositories>
{repos}
</repositories>

<parent_documents>
{docs or "- none"}
</parent_documents>

Rules:
- Use only repositories marked `plannable: yes`, by their key.
- At most {MAX_TASKS} tasks; prefer the fewest tasks that keep each PR reviewable.
- Task ids and branch slugs are lowercase words joined by single dashes, no `/`.
  Keep task ids short (`t1`, `t2`, ...): they name the task's agents. Branch slugs
  describe the change.
- {prefix} Respect each repository's `max branch_slug length` and `max task id
  length`: longer names break the git and agent naming limits.
- When work spans a backend and a frontend, write the API contract first in
  `api_contract` (endpoints, payloads, errors) so both sides can run in parallel; set
  it to null when no interface is shared.
- `depends_on` lists task ids that must be merged first. Two tasks of the same
  repository whose `touches` overlap must be ordered by `depends_on`.
- `touches` lists repo-relative paths or modules each task changes (`.` = whole repo).
- Write each task `body` and `acceptance` in the same language as the owner's task;
  the body is the full brief a developer agent receives (context, steps, tests).

Return only JSON matching this schema, no prose:
{answer_schema()}
"""


def repair_prompt(original: str, previous_answer: str, violations: Sequence[str]) -> str:
    listed = "\n".join(f"- {v}" for v in violations)
    return f"""\
{original}

Your previous answer was rejected:

<previous_answer>
{previous_answer.strip()}
</previous_answer>

Violations:
{listed}

Fix every violation and answer again with the complete plan as JSON only.
"""


def _repo_section(target: RepoTarget, digest: str | None, prefix: str, stem: str) -> str:
    profile = target.profile
    kinds = "+".join(k.value for k in target.kinds)
    lines = [
        f"### {target.key} (folder `{profile.path}`)",
        f"- kinds: {kinds}",
        f"- plannable: {'yes' if target.registrable else 'no (not a development repo)'}",
        f"- stack: {', '.join(profile.stack) or 'unknown'}",
        f"- base branch: {profile.base_branch or 'unknown'}",
    ]
    commands = profile.commands
    for label, command in (("dev", commands.dev), ("test", commands.test), ("e2e", commands.e2e)):
        if command:
            lines.append(f"- {label} command: `{command}`")
    if target.registrable:
        lines.append(f"- max branch_slug length: {max(MAX_BRANCH - len(prefix), 0)}")
        lines.append(f"- max task id length: {max(target.suffix_budget - len(stem), 0)}")
    if digest:
        lines += ["", "<digest>", digest.strip(), "</digest>"]
    return "\n".join(lines)

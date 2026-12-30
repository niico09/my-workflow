"""The prompts herdr-orq sends to the planner model.

Everything the planner needs is inline (repos, commands, context digests, document
summaries, the parent's goals and principles), so it can plan without exploring. Instructions
are in English; the task bodies it writes are in the owner's language.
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

    from herdr_kit.harness.domain.harness import Harness
    from herdr_kit.planning.application.guidance import GuidanceDocument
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
    guidance: Sequence[GuidanceDocument] = ()


PLANNING_TEMPLATES = (
    "planning.plan",
    "planning.guidance",
    "planning.explore_tools",
    "planning.explore_none",
    "planning.prefix_given",
    "planning.prefix_none",
    "planning.repair",
)
"""Every harness template the planner renders."""


def planning_prompt(material: PlanningMaterial, harness: Harness) -> str:
    repos = "\n\n".join(
        _repo_section(t, material.digests.get(t.key), material.branch_prefix, material.suffix_stem)
        for t in material.targets.values()
    )
    in_full = {g.name for g in material.guidance}
    docs = "\n".join(
        f"- `{d.path}` ({d.category.value}): {d.summary}"
        for d in material.docs
        if d.summary and d.category is not DocCategory.SECRET and d.path not in in_full
    )
    explore = harness.render(
        "planning.explore_tools" if material.explore else "planning.explore_none"
    )
    prefix = (
        harness.render("planning.prefix_given", branch_prefix=material.branch_prefix)
        if material.branch_prefix
        else harness.render("planning.prefix_none")
    )
    return harness.render(
        "planning.plan",
        explore=explore,
        task=material.task.strip(),
        repos=repos,
        docs=docs or "- none",
        guidance=_guidance_section(material.guidance, harness),
        max_tasks=str(MAX_TASKS),
        prefix=prefix,
        answer_schema=answer_schema(),
    )


def _guidance_section(documents: Sequence[GuidanceDocument], harness: Harness) -> str:
    """The guidance block with its rules, or nothing at all for a parent without it."""
    if not documents:
        return ""
    rendered = "\n".join(
        f'<document name="{d.name}"{' truncated="true"' if d.truncated else ""}>\n'
        f"{d.text}\n</document>"
        for d in documents
    )
    return "\n" + harness.render("planning.guidance", documents=rendered).rstrip("\n") + "\n"


def repair_prompt(
    harness: Harness, original: str, previous_answer: str, violations: Sequence[str]
) -> str:
    return harness.render(
        "planning.repair",
        original=original,
        previous_answer=previous_answer.strip(),
        violations="\n".join(f"- {v}" for v in violations),
    )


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

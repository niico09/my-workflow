"""The JSON shape the planner model must answer with, and its conversion to a plan.

The pydantic models are the single source of the schema shown to the model
(:func:`answer_schema`) and of the shape check on its answer. The model names branch
*slugs*; the full branch (ticket prefix + slug) is composed here, deterministically.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, Field

from herdr_kit.planning.domain.plan import Plan, PlannedTask


class TaskAnswer(BaseModel):
    id: str = Field(description="lowercase slug, unique in the plan, e.g. 'favorites-api'")
    repo: str = Field(description="herdr-flow repo key from the repository list")
    branch_slug: str = Field(
        description="lowercase slug without '/'; the ticket prefix is added for you"
    )
    title: str
    body: str = Field(description="Markdown task for the developer, in the owner's language")
    depends_on: list[str] = Field(default_factory=list[str])
    touches: list[str] = Field(
        default_factory=list[str], description="repo-relative paths or modules it changes"
    )
    acceptance: list[str] = Field(default_factory=list[str])


class PlanAnswer(BaseModel):
    scope: str
    api_contract: str | None = Field(
        default=None, description="Markdown contract shared by every task, or null"
    )
    tasks: list[TaskAnswer]

    def to_plan(self, branch_prefix: str) -> Plan:
        return Plan(
            scope=self.scope.strip(),
            api_contract=(self.api_contract or "").strip() or None,
            tasks=tuple(_task(t, branch_prefix) for t in self.tasks),
        )


def answer_schema() -> str:
    return json.dumps(PlanAnswer.model_json_schema(), indent=1)


def _task(answer: TaskAnswer, branch_prefix: str) -> PlannedTask:
    return PlannedTask(
        id=answer.id.strip(),
        repo=answer.repo.strip(),
        branch=f"{branch_prefix}{answer.branch_slug.strip()}",
        title=answer.title.strip(),
        body=answer.body.strip(),
        depends_on=tuple(d.strip() for d in answer.depends_on),
        touches=tuple(t.strip() for t in answer.touches if t.strip()),
        acceptance=tuple(a.strip() for a in answer.acceptance if a.strip()),
    )

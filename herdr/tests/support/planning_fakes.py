"""Fakes for the planning ports: a parent context and a scripted agent runner."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from herdr_kit.shared.ports.agent_runner import (
    AgentPolicyUnsupported,
    AgentRequest,
    AgentResult,
    AgentRunnerError,
    AgentUsage,
    ToolPolicy,
)
from support.planning_fixtures import DIGESTS, acme_manifest

if TYPE_CHECKING:
    from herdr_kit.workspace.domain.manifest import ParentManifest


@dataclass
class FakeParentContext:
    manifest: ParentManifest | None = field(default_factory=acme_manifest)
    digests: dict[str, str] = field(
        default_factory=lambda: {f"context/{k}.md": v for k, v in DIGESTS.items()}
    )
    documents: dict[str, str] = field(default_factory=dict[str, str])

    def load_manifest(self) -> ParentManifest | None:
        return self.manifest

    def read_digest(self, digest_path: str) -> str | None:
        return self.digests.get(digest_path)

    def read_document(self, name: str, max_bytes: int) -> str | None:
        text = self.documents.get(name)
        return None if text is None else text.encode()[:max_bytes].decode(errors="replace")


@dataclass
class ScriptedRunner:
    """Answers with the queued texts (or raises the queued errors) in order."""

    answers: list[str | AgentRunnerError] = field(default_factory=list)
    name: str = "claude"
    path_denies: bool = True
    requests: list[AgentRequest] = field(default_factory=list)
    usage: AgentUsage = field(default_factory=AgentUsage)
    model: str | None = None

    @property
    def backend(self) -> str:
        return self.name

    @property
    def supports_path_denies(self) -> bool:
        return self.path_denies

    def run(self, request: AgentRequest) -> AgentResult:
        if request.tools is ToolPolicy.READ_ONLY and not self.path_denies:
            raise AgentPolicyUnsupported(f"{self.name}: cannot deny paths")
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, AgentRunnerError):
            raise answer
        return AgentResult(answer, self.name, self.model, self.usage)


def answer_task(  # noqa: PLR0913 (a test builder with defaults)
    task_id: str,
    repo: str = "acme-be",
    *,
    branch_slug: str | None = None,
    depends_on: tuple[str, ...] = (),
    touches: tuple[str, ...] = (),
    body: str = "Implementá el endpoint.",
) -> dict[str, object]:
    return {
        "id": task_id,
        "repo": repo,
        "branch_slug": branch_slug or task_id,
        "title": f"Do {task_id}",
        "body": body,
        "depends_on": list(depends_on),
        "touches": list(touches),
        "acceptance": [f"{task_id} works"],
    }


def answer_json(*tasks: dict[str, object], contract: str | None = "POST /things") -> str:
    return json.dumps({"scope": "Add things", "api_contract": contract, "tasks": list(tasks)})


VALID_ANSWER = answer_json(
    answer_task("api", "acme-be", touches=("functions/src/routes",)),
    answer_task("screen", "acme-fe", touches=("app",)),
)

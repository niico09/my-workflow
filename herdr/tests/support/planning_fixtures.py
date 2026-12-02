"""A synthetic parent shaped like a real one: a backend, a frontend+e2e and a QA harness.

The repo names, kinds and commands mirror a real manifest's shape; every text (digests,
doc summaries) is invented for tests.
"""

from __future__ import annotations

from herdr_kit.flow.domain.config import FlowConfig
from herdr_kit.planning.domain.plan import Plan, PlannedTask
from herdr_kit.planning.domain.targets import RepoTarget, targets_from
from herdr_kit.workspace.domain.classification import Confidence, RepoKind
from herdr_kit.workspace.domain.docs import DocCategory
from herdr_kit.workspace.domain.manifest import (
    DocEntry,
    ParentManifest,
    RepoProfile,
    SummarySource,
)
from herdr_kit.workspace.domain.qa import QaHarness
from herdr_kit.workspace.domain.stack import Commands

PARENT_DIR = "/work/Acme"

DIGESTS = {
    "Acme-be": "# Acme-be\nExpress API on Firebase Functions. Routes in functions/src/routes.\n",
    "Acme-fe": "# Acme-fe\nExpo + React Native app. Screens live in app/, API client in src/api.\n",
    "qa-lab": "# qa-lab\nQA harness: client-up.sh brings a client stack up.\n",
}


def _repo(
    name: str,
    kinds: tuple[RepoKind, ...],
    stack: tuple[str, ...],
    commands: Commands,
    qa: QaHarness | None = None,
) -> RepoProfile:
    return RepoProfile(
        name=name,
        path=name,
        kinds=kinds,
        confidence=Confidence.HIGH,
        evidence=(),
        stack=stack,
        commands=commands,
        branch="development",
        base_branch="main",
        head_sha="0" * 40,
        fingerprint="f" * 64,
        digest_path=f"context/{name}.md",
        digest_source=SummarySource.LLM,
        qa=qa,
    )


def acme_manifest() -> ParentManifest:
    return ParentManifest(
        parent="Acme",
        generated_at="2026-11-27T02:00:58+00:00",
        repos=(
            _repo(
                "Acme-be",
                (RepoKind.BACKEND,),
                ("express", "firebase", "node"),
                Commands(dev="npm run dev", test="npm run test", e2e=None),
            ),
            _repo(
                "Acme-fe",
                (RepoKind.FRONTEND, RepoKind.E2E),
                ("expo", "react"),
                Commands(dev="npm run start", test="npm run test", e2e="npm run test:e2e"),
            ),
            _repo(
                "qa-lab",
                (RepoKind.QA,),
                ("node",),
                Commands(dev=None, test=None, e2e=None),
                QaHarness(("manifests/acme.json",), "scripts/client-up.sh"),
            ),
        ),
        docs=(
            DocEntry("AuthKey_TEST.p8", DocCategory.SECRET, None, None, None),
            DocEntry(
                "roadmap.md",
                DocCategory.EVOLUTIVO,
                "Invented roadmap for the next quarter.",
                "a" * 64,
                SummarySource.LLM,
            ),
        ),
    )


def flow_document(prefix: str | None = "ACME") -> dict[str, object]:
    """A flow.json with short agent names (``be-1``) and a commit key prefix."""
    extra: dict[str, object] = {"commit_key_prefix": prefix} if prefix else {}
    return {
        "repos": {
            "acme-be": {
                "path": f"{PARENT_DIR}/Acme-be",
                "worker": "be-1",
                "gates": {"qa": "be-qa", "review": "be-review"},
                **extra,
            },
            "acme-fe": {
                "path": f"{PARENT_DIR}/Acme-fe",
                "worker": "fe-1",
                "gates": {"qa": "fe-qa", "review": "fe-review"},
                **extra,
            },
        }
    }


def acme_targets(prefix: str | None = "ACME") -> dict[str, RepoTarget]:
    config = FlowConfig.from_document(flow_document(prefix), "flow.json")
    return targets_from(acme_manifest(), config, PARENT_DIR)


def task(
    task_id: str,
    repo: str = "acme-be",
    branch: str | None = None,
    depends_on: tuple[str, ...] = (),
    touches: tuple[str, ...] = (),
) -> PlannedTask:
    return PlannedTask(
        id=task_id,
        repo=repo,
        branch=branch or task_id,
        title=f"Do {task_id}",
        body=f"Implement {task_id}.",
        depends_on=depends_on,
        touches=touches,
        acceptance=(f"{task_id} works",),
    )


def plan(*tasks: PlannedTask, contract: str | None = None) -> Plan:
    return Plan(scope="Add a thing", tasks=tasks, api_contract=contract)

"""The parent manifest document: versioned, round-trippable, rejected when foreign."""

from __future__ import annotations

import pytest

from herdr_kit.workspace.domain.classification import Confidence, RepoKind
from herdr_kit.workspace.domain.docs import DocCategory
from herdr_kit.workspace.domain.manifest import (
    SCHEMA_VERSION,
    DocEntry,
    ManifestFormatError,
    ParentManifest,
    RepoProfile,
    SummarySource,
)
from herdr_kit.workspace.domain.qa import QaHarness
from herdr_kit.workspace.domain.stack import Commands

PROFILE = RepoProfile(
    name="Acme-fe",
    path="Acme-fe",
    kinds=(RepoKind.FRONTEND, RepoKind.E2E),
    confidence=Confidence.HIGH,
    evidence=("frontend: dependency react",),
    stack=("expo", "node"),
    commands=Commands(dev="npm run start", test="npm run test", e2e="npm run test:e2e"),
    branch="main",
    base_branch="main",
    head_sha="abc123",
    fingerprint="f" * 64,
    digest_path="context/Acme-fe.md",
    digest_source=SummarySource.LLM,
)
QA_PROFILE = RepoProfile(
    name="qa-lab",
    path="qa-lab",
    kinds=(RepoKind.QA,),
    confidence=Confidence.HIGH,
    evidence=("qa: file scripts/client-up.sh",),
    stack=(),
    commands=Commands(dev=None, test=None, e2e=None),
    branch="main",
    base_branch="main",
    head_sha="def456",
    fingerprint="q" * 64,
    digest_path="context/qa-lab.md",
    digest_source=SummarySource.DETERMINISTIC,
    qa=QaHarness(manifests=("manifests/acme.json",), up_script="scripts/client-up.sh"),
)
MANIFEST = ParentManifest(
    parent="Acme",
    generated_at="2026-11-26T12:00:00+00:00",
    repos=(PROFILE, QA_PROFILE),
    docs=(
        DocEntry("AuthKey_X.p8", DocCategory.SECRET, None, None, None),
        DocEntry("roadmap.md", DocCategory.EVOLUTIVO, "Plan.", "h" * 64, SummarySource.LLM),
    ),
)


PROFILE_DOCUMENT = MANIFEST.to_document()["repos"][0]


def test_the_document_round_trips() -> None:
    assert ParentManifest.from_document(MANIFEST.to_document()) == MANIFEST


def test_the_document_is_versioned_and_secret_entries_carry_no_summary() -> None:
    document = MANIFEST.to_document()

    assert document["schema_version"] == SCHEMA_VERSION
    assert document["docs"][0] == {
        "path": "AuthKey_X.p8",
        "category": "secret",
        "summary": None,
        "content_hash": None,
        "summary_source": None,
    }
    assert document["repos"][0]["kinds"] == ["frontend", "e2e"]
    assert document["repos"][0]["qa"] is None
    assert document["repos"][1]["qa"] == {
        "manifests": ["manifests/acme.json"],
        "up_script": "scripts/client-up.sh",
    }
    assert document["repos"][0]["commands"] == {
        "dev": "npm run start",
        "test": "npm run test",
        "e2e": "npm run test:e2e",
    }


def test_a_version_1_document_still_loads_without_qa_metadata() -> None:
    document = MANIFEST.to_document()
    document["schema_version"] = 1
    for repo in document["repos"]:
        del repo["qa"]

    loaded = ParentManifest.from_document(document)

    assert [r.qa for r in loaded.repos] == [None, None]
    assert loaded.repos[1].kinds == (RepoKind.QA,)


@pytest.mark.parametrize(
    "document",
    [
        [],
        {"schema_version": SCHEMA_VERSION + 1},
        {**MANIFEST.to_document(), "repos": [{"name": "x"}]},
        {**MANIFEST.to_document(), "repos": [{**PROFILE_DOCUMENT, "qa": {"manifests": "x"}}]},
        {**MANIFEST.to_document(), "docs": [{"path": "a.md", "category": "nope"}]},
    ],
)
def test_a_foreign_or_broken_document_is_a_format_error(document: object) -> None:
    with pytest.raises(ManifestFormatError):
        ParentManifest.from_document(document)


def test_lookups_by_name_and_path() -> None:
    assert MANIFEST.repo("Acme-fe") == PROFILE
    assert MANIFEST.repo("nope") is None
    assert MANIFEST.doc("roadmap.md") is MANIFEST.docs[1]

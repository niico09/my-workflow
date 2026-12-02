"""The deterministic repo classifier: kinds, confidence and evidence from signals."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from herdr_kit.workspace.domain.classification import Confidence, RepoKind, classify
from herdr_kit.workspace.domain.signals import Manifest, RepoSignals


def signals(
    *files: str,
    deps: tuple[str, ...] = (),
    scripts: tuple[str, ...] = (),
    manifest: str = "package.json",
) -> RepoSignals:
    manifests = (
        (Manifest(manifest, frozenset(deps), frozenset(scripts)),) if deps or scripts else ()
    )
    return RepoSignals(files=frozenset(files), manifests=manifests)


ACME_BE = signals(
    "firebase.json",
    "functions/",
    "functions/package.json",
    "package.json",
    "app.json",
    "docker-compose.yml",
    "infra/",
    deps=("firebase-functions", "firebase-admin"),
    scripts=("dev", "test"),
)
ACME_FE = signals(
    "package.json",
    "e2e.config.ts",
    "tests/",
    "tests/smoke.e2e.ts",
    "tsconfig.json",
    "app.json",
    deps=("expo", "react", "react-native", "e2e"),
    scripts=("start", "web", "test", "test:e2e"),
)
QA_FARM = signals(
    "README.md",
    "agents/",
    "agents/qa-tester.md",
    "agents/triage.md",
    "manifests/",
    "manifests/acme.json",
    "scripts/",
    "scripts/client-up.sh",
    "templates/",
    "templates/findings.md",
    "reports/",
)

CASES = [
    (ACME_BE, (RepoKind.BACKEND,)),
    (ACME_FE, (RepoKind.FRONTEND, RepoKind.E2E)),
    (signals("pom.xml", "src/"), (RepoKind.BACKEND,)),
    (signals("build.gradle.kts"), (RepoKind.BACKEND,)),
    (signals("go.mod"), (RepoKind.BACKEND,)),
    (signals("package.json", deps=("express",)), (RepoKind.BACKEND,)),
    (signals("package.json", deps=("next", "react")), (RepoKind.FRONTEND,)),
    (signals("package.json", "angular.json", deps=("@angular/core",)), (RepoKind.FRONTEND,)),
    (signals("package.json", "vite.config.ts"), (RepoKind.FRONTEND,)),
    (signals("playwright.config.ts", "package.json"), (RepoKind.E2E,)),
    (signals("cypress.config.js"), (RepoKind.E2E,)),
    (signals("package.json", deps=("@playwright/test",)), (RepoKind.E2E,)),
    (signals("main.tf", "variables.tf"), (RepoKind.INFRA,)),
    (signals("Chart.yaml"), (RepoKind.INFRA,)),
    (signals("package.json", "README.md", deps=("lodash",)), (RepoKind.LIBRARY,)),
    (signals("pyproject.toml"), (RepoKind.LIBRARY,)),
    (signals("README.md", "notes/"), (RepoKind.UNKNOWN,)),
    (signals(), (RepoKind.UNKNOWN,)),
    (QA_FARM, (RepoKind.QA,)),
    (signals("scripts/client-up.sh", "templates/findings.md"), (RepoKind.QA,)),
    (signals("manifests/acme.json", "agents/qa-tester.md"), (RepoKind.QA,)),
    (signals("scripts/client-up.sh", "README.md"), (RepoKind.UNKNOWN,)),
    (signals("manifests/acme.json", "package.json"), (RepoKind.LIBRARY,)),
    (signals("agents/qa-tester.md", "templates/findings.md"), (RepoKind.UNKNOWN,)),
]


def test_known_layouts_classify_to_their_kinds() -> None:
    for repo, kinds in CASES:
        assert classify(repo).kinds == kinds, repo


def test_marker_matches_are_high_confidence_with_evidence() -> None:
    result = classify(ACME_FE)

    assert result.confidence is Confidence.HIGH
    assert "frontend: dependency react" in result.evidence
    assert "e2e: file e2e.config.ts" in result.evidence
    assert "e2e: file tests/smoke.e2e.ts" in result.evidence
    assert "e2e: script test:e2e" in result.evidence


def test_a_qa_harness_is_high_confidence_with_its_files_as_evidence() -> None:
    result = classify(QA_FARM)

    assert result.confidence is Confidence.HIGH
    assert result.evidence == (
        "qa: file manifests/acme.json",
        "qa: file scripts/client-up.sh",
        "qa: file agents/qa-tester.md",
        "qa: file templates/findings.md",
    )


def test_firebase_needs_its_functions_folder_to_be_a_backend() -> None:
    assert classify(signals("firebase.json")).kinds == (RepoKind.UNKNOWN,)
    assert "backend: files firebase.json + functions/" in classify(ACME_BE).evidence


def test_a_frontend_dependency_in_a_nested_manifest_counts() -> None:
    nested = signals("functions/package.json", deps=("express",), manifest="functions/package.json")

    assert classify(nested).kinds == (RepoKind.BACKEND,)
    assert "backend: dependency express (functions/package.json)" in classify(nested).evidence


def test_fallback_kinds_are_low_confidence() -> None:
    assert classify(signals("pyproject.toml")).confidence is Confidence.LOW
    assert classify(signals()).confidence is Confidence.LOW
    assert classify(signals()).evidence == ("unknown: no known marker",)


FILE_NAMES = st.sampled_from(
    [
        "pom.xml",
        "go.mod",
        "firebase.json",
        "functions/",
        "package.json",
        "e2e.config.ts",
        "main.tf",
        "README.md",
        "tests/a.e2e.ts",
        "vite.config.ts",
        "pyproject.toml",
        "scripts/client-up.sh",
        "manifests/acme.json",
        "agents/qa-tester.md",
    ]
)
DEPS = st.sampled_from(["react", "express", "cypress", "lodash", "expo", "left-pad"])


@given(st.frozensets(FILE_NAMES), st.frozensets(DEPS))
def test_classification_invariants(files: frozenset[str], deps: frozenset[str]) -> None:
    repo = RepoSignals(files=files, manifests=(Manifest("package.json", deps, frozenset()),))
    result = classify(repo)

    assert result == classify(repo)
    assert result.kinds
    assert list(result.kinds) == sorted(set(result.kinds), key=list(RepoKind).index)
    fallback = {RepoKind.LIBRARY, RepoKind.UNKNOWN}
    if set(result.kinds) & fallback:
        assert len(result.kinds) == 1
        assert result.confidence is Confidence.LOW
    else:
        assert result.confidence is Confidence.HIGH
    for kind in result.kinds:
        assert any(line.startswith(f"{kind.value}: ") for line in result.evidence)

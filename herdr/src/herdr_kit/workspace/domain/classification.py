"""Deterministic repo classification from :class:`RepoSignals`.

Each kind has marker rules; a repo gets every kind whose markers match, with one
evidence line per match (``"<kind>: <what matched>"``). Without any marker the repo is
a ``library`` when it has a build manifest, else ``unknown``; both fallbacks are
:attr:`Confidence.LOW`, the only case where an LLM may refine the answer. A ``qa``
harness is recognized by a combination of files (:mod:`herdr_kit.workspace.domain.qa`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from herdr_kit.workspace.domain.qa import qa_marker_files

if TYPE_CHECKING:
    from herdr_kit.workspace.domain.signals import RepoSignals


class RepoKind(StrEnum):
    """Declaration order is the order kinds are reported in."""

    BACKEND = "backend"
    FRONTEND = "frontend"
    E2E = "e2e"
    QA = "qa"
    """QA harness or tooling that tests other repos; never a development repo."""
    LIBRARY = "library"
    INFRA = "infra"
    UNKNOWN = "unknown"


class Confidence(StrEnum):
    HIGH = "high"
    LOW = "low"


@dataclass(frozen=True, slots=True)
class Classification:
    kinds: tuple[RepoKind, ...]
    """Unique, in :class:`RepoKind` declaration order, never empty."""
    confidence: Confidence
    evidence: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Markers:
    files: frozenset[str] = frozenset()
    file_patterns: tuple[re.Pattern[str], ...] = ()
    dependencies: frozenset[str] = frozenset()
    scripts: frozenset[str] = frozenset()


_RULES: dict[RepoKind, _Markers] = {
    RepoKind.BACKEND: _Markers(
        files=frozenset({"pom.xml", "build.gradle", "build.gradle.kts", "go.mod", "manage.py"}),
        dependencies=frozenset(
            {"express", "fastify", "@nestjs/core", "koa", "hono", "firebase-functions"}
        ),
    ),
    RepoKind.FRONTEND: _Markers(
        files=frozenset({"angular.json", "next.config.js", "next.config.mjs", "next.config.ts"}),
        file_patterns=(re.compile(r"^vite\.config\.[cm]?[jt]s$"),),
        dependencies=frozenset(
            {
                "react",
                "react-native",
                "next",
                "vite",
                "expo",
                "@angular/core",
                "vue",
                "svelte",
                "nuxt",
                "solid-js",
            }
        ),
    ),
    RepoKind.E2E: _Markers(
        files=frozenset({"cypress.json", "e2e/"}),
        file_patterns=(
            re.compile(r"^(e2e|playwright|cypress)\.config\.[cm]?[jt]s$"),
            re.compile(r"^\.detoxrc(\.[a-z]+)?$"),
            re.compile(r"^(tests?|e2e)/[^/]+\.e2e\.[cm]?[jt]sx?$"),
        ),
        dependencies=frozenset({"@playwright/test", "cypress", "detox", "e2e"}),
        scripts=frozenset({"test:e2e", "e2e"}),
    ),
    RepoKind.QA: _Markers(),
    RepoKind.INFRA: _Markers(
        files=frozenset({"Chart.yaml", "Pulumi.yaml", "kustomization.yaml", "ansible.cfg"}),
        file_patterns=(re.compile(r"^[^/]+\.tf$"),),
    ),
}
_BUILD_MANIFESTS = frozenset(
    {"package.json", "pyproject.toml", "setup.py", "Cargo.toml", "composer.json", "Gemfile"}
)


def _evidence(kind: RepoKind, markers: _Markers, signals: RepoSignals) -> list[str]:
    found = [f"file {path}" for path in sorted(signals.files) if path in markers.files]
    found += [
        f"file {path}"
        for path in sorted(signals.files)
        if path not in markers.files and any(p.match(path) for p in markers.file_patterns)
    ]
    for manifest in sorted(signals.manifests, key=lambda m: m.path):
        where = "" if manifest.path == "package.json" else f" ({manifest.path})"
        found += [
            f"dependency {dep}{where}"
            for dep in sorted(manifest.dependencies & markers.dependencies)
        ]
        found += [f"script {name}{where}" for name in sorted(manifest.scripts & markers.scripts)]
    if kind is RepoKind.BACKEND and signals.has("firebase.json") and signals.has("functions/"):
        found.append("files firebase.json + functions/")
    if kind is RepoKind.QA:
        found += [f"file {path}" for path in qa_marker_files(signals)]
    return [f"{kind.value}: {line}" for line in found]


def classify(signals: RepoSignals) -> Classification:
    kinds: list[RepoKind] = []
    evidence: list[str] = []
    for kind, markers in _RULES.items():
        lines = _evidence(kind, markers, signals)
        if lines:
            kinds.append(kind)
            evidence += lines
    if kinds:
        kinds.sort(key=list(RepoKind).index)
        return Classification(tuple(kinds), Confidence.HIGH, tuple(evidence))
    manifests = sorted(signals.files & _BUILD_MANIFESTS)
    if manifests:
        lines = tuple(f"library: manifest {name} without app markers" for name in manifests)
        return Classification((RepoKind.LIBRARY,), Confidence.LOW, lines)
    return Classification((RepoKind.UNKNOWN,), Confidence.LOW, ("unknown: no known marker",))

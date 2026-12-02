"""How to run a repo and what it is built with, as far as its signals tell."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from herdr_kit.workspace.domain.signals import Manifest, RepoSignals

_DEV_SCRIPTS = ("dev", "start", "web")
_TEST_SCRIPTS = ("test",)
_E2E_SCRIPTS = ("test:e2e", "e2e")
_LOCKFILES = (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"))
_STACK_FILES = {
    "package.json": "node",
    "tsconfig.json": "typescript",
    "firebase.json": "firebase",
    "pom.xml": "maven",
    "build.gradle": "gradle",
    "build.gradle.kts": "gradle",
    "go.mod": "go",
    "pyproject.toml": "python",
    "Dockerfile": "docker",
    "docker-compose.yml": "docker",
}
_STACK_DEPENDENCIES = {
    "expo": "expo",
    "react": "react",
    "react-native": "react-native",
    "next": "next",
    "@angular/core": "angular",
    "vue": "vue",
    "express": "express",
    "firebase-functions": "firebase",
    "@nestjs/core": "nestjs",
}


@dataclass(frozen=True, slots=True)
class Commands:
    dev: str | None = None
    test: str | None = None
    e2e: str | None = None


def _package_manager(signals: RepoSignals) -> str:
    return next((pm for lockfile, pm in _LOCKFILES if signals.has(lockfile)), "npm")


def _script_command(signals: RepoSignals, names: tuple[str, ...]) -> str | None:
    """The first script found, the root manifest first, then nested ones by path."""
    pm = _package_manager(signals)
    ordered: list[Manifest] = sorted(signals.manifests, key=lambda m: (m.folder != "", m.path))
    for manifest in ordered:
        for name in names:
            if name in manifest.scripts:
                command = f"{pm} run {name}"
                return f"cd {manifest.folder} && {command}" if manifest.folder else command
    return None


def _build_test_command(signals: RepoSignals) -> str | None:
    if signals.has("pom.xml"):
        return "./mvnw test" if signals.has("mvnw") else "mvn test"
    if signals.has("build.gradle") or signals.has("build.gradle.kts"):
        return "./gradlew test" if signals.has("gradlew") else "gradle test"
    if signals.has("go.mod"):
        return "go test ./..."
    return None


def detect_commands(signals: RepoSignals) -> Commands:
    return Commands(
        dev=_script_command(signals, _DEV_SCRIPTS),
        test=_script_command(signals, _TEST_SCRIPTS) or _build_test_command(signals),
        e2e=_script_command(signals, _E2E_SCRIPTS),
    )


def detect_stack(signals: RepoSignals) -> tuple[str, ...]:
    labels = {label for path, label in _STACK_FILES.items() if signals.has(path)}
    for manifest in signals.manifests:
        labels |= {
            _STACK_DEPENDENCIES[d] for d in manifest.dependencies if d in _STACK_DEPENDENCIES
        }
    return tuple(sorted(labels))

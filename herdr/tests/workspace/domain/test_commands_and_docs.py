"""Run commands and stack labels from signals; doc categories from paths."""

from __future__ import annotations

import pytest

from herdr_kit.workspace.domain.docs import DocCategory, categorize
from herdr_kit.workspace.domain.signals import Manifest, RepoSignals
from herdr_kit.workspace.domain.stack import Commands, detect_commands, detect_stack


def repo(*files: str, manifests: tuple[Manifest, ...] = ()) -> RepoSignals:
    return RepoSignals(files=frozenset(files), manifests=manifests)


def scripts(path: str, *names: str) -> Manifest:
    return Manifest(path, frozenset(), frozenset(names))


def test_npm_scripts_give_dev_test_and_e2e_commands() -> None:
    signals = repo(
        "package.json", manifests=(scripts("package.json", "start", "web", "test", "test:e2e"),)
    )

    assert detect_commands(signals) == Commands(
        dev="npm run start", test="npm run test", e2e="npm run test:e2e"
    )


def test_the_lockfile_picks_the_package_manager() -> None:
    signals = repo("pnpm-lock.yaml", manifests=(scripts("package.json", "dev"),))

    assert detect_commands(signals).dev == "pnpm run dev"


def test_a_nested_manifest_runs_from_its_folder_when_the_root_lacks_the_script() -> None:
    signals = repo(
        manifests=(scripts("package.json", "dev"), scripts("functions/package.json", "test"))
    )

    assert detect_commands(signals) == Commands(
        dev="npm run dev", test="cd functions && npm run test"
    )


@pytest.mark.parametrize(
    ("files", "test"),
    [
        (("pom.xml",), "mvn test"),
        (("pom.xml", "mvnw"), "./mvnw test"),
        (("build.gradle", "gradlew"), "./gradlew test"),
        (("go.mod",), "go test ./..."),
    ],
)
def test_jvm_and_go_builds_have_a_test_command(files: tuple[str, ...], test: str) -> None:
    assert detect_commands(repo(*files)).test == test


def test_nothing_detectable_gives_no_commands() -> None:
    assert detect_commands(repo("README.md")) == Commands()


def test_stack_labels_are_sorted_and_unique() -> None:
    signals = repo(
        "package.json",
        "tsconfig.json",
        "firebase.json",
        manifests=(
            Manifest("package.json", frozenset({"expo", "react", "react-native"}), frozenset()),
        ),
    )

    assert detect_stack(signals) == (
        "expo",
        "firebase",
        "node",
        "react",
        "react-native",
        "typescript",
    )


@pytest.mark.parametrize(
    ("path", "category"),
    [
        ("deploy-guide.md", DocCategory.DEPLOY),
        ("docs/release-notes.md", DocCategory.DEPLOY),
        ("relevamiento.md", DocCategory.EVOLUTIVO),
        ("roadmap.md", DocCategory.EVOLUTIVO),
        ("notas/reunion-2026.md", DocCategory.NOTES),
        ("app.config.yaml", DocCategory.CONFIG),
        ("settings.toml", DocCategory.CONFIG),
        ("index.html", DocCategory.OTHER),
        ("specification.md", DocCategory.EVOLUTIVO),
    ],
)
def test_doc_categories_come_from_path_words(path: str, category: DocCategory) -> None:
    assert categorize(path) is category

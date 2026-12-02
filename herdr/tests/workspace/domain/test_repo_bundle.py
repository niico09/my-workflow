"""Which tracked files a tool-less repo digest gets to see, and in what order."""

from __future__ import annotations

from herdr_kit.workspace.domain.context_bundle import repo_bundle_picks, tree_order

TRACKED = [
    "src/components/Button.tsx",
    "src/index.ts",
    "README.md",
    "CLAUDE.md",
    "AGENTS.md",
    "docs/architecture.md",
    "docs/deep/nested.md",
    "package.json",
    "functions/package.json",
    "functions/index.ts",
    "pyproject.toml",
    ".env",
    "certs/server.pem",
    "docs/diagram.png",
    "app.json",
]


def test_guides_come_first_then_docs_manifests_and_entry_points() -> None:
    paths = [pick.path for pick in repo_bundle_picks(TRACKED)]

    assert paths == [
        "AGENTS.md",
        "CLAUDE.md",
        "README.md",
        "docs/architecture.md",
        "package.json",
        "pyproject.toml",
        "functions/package.json",
        "functions/index.ts",
        "src/index.ts",
    ]


def test_secret_and_binary_files_are_never_picked() -> None:
    paths = {pick.path for pick in repo_bundle_picks(TRACKED)}

    assert not paths & {".env", "certs/server.pem", "docs/diagram.png"}


def test_every_pick_carries_a_byte_cap() -> None:
    assert all(0 < pick.max_bytes <= 8 * 1024 for pick in repo_bundle_picks(TRACKED))


def test_the_tree_is_shallowest_first() -> None:
    assert tree_order(["b/c/d.ts", "z.md", "a/b.ts"]) == ["z.md", "a/b.ts", "b/c/d.ts"]

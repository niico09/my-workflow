"""Non-repo folders: bundle selection, fingerprints, deterministic descriptions."""

from __future__ import annotations

from herdr_kit.workspace.domain.context_bundle import BundleFile, render_bundle
from herdr_kit.workspace.domain.folders import (
    FolderListing,
    bundle_files,
    describe_folder,
    folder_fingerprint,
    package_outline,
)

WEB = FolderListing(
    "web",
    (
        "web/README.md",
        "web/build.mjs",
        "web/index.html",
        "web/package.json",
        "web/AuthKey_X.p8",
        "web/assets/logo.png",
        "web/data/inventario.json",
        "web/docs/a.md",
        "web/docs/b.md",
        "web/docs/c.md",
        "web/propiedades/casa-1.html",
        "web/propiedades/casa-2.html",
    ),
    total=12,
)


def test_a_listing_names_its_entry_with_a_trailing_slash_and_hides_secrets() -> None:
    assert WEB.path == "web/"
    assert "web/AuthKey_X.p8" not in WEB.visible
    assert WEB.secret_count == 1


def test_bundle_files_are_readmes_first_then_shallow_prose_and_one_package_json() -> None:
    assert bundle_files(WEB) == (
        "web/README.md",
        "web/docs/a.md",
        "web/docs/b.md",
        "web/package.json",
    )


def test_bundle_files_never_include_secret_or_binary_files() -> None:
    listing = FolderListing("x", ("x/secret-notes.md", "x/.env.md", "x/a.png", "x/ok.txt"), 4)

    assert bundle_files(listing) == ("x/ok.txt",)


def test_the_fingerprint_moves_with_the_listing_and_with_included_hashes() -> None:
    base = folder_fingerprint(WEB, {"web/README.md": "h1"})

    assert base == folder_fingerprint(WEB, {"web/README.md": "h1"})
    assert base != folder_fingerprint(WEB, {"web/README.md": "h2"})
    grown = FolderListing("web", (*WEB.files, "web/new.html"), 13)
    assert base != folder_fingerprint(grown, {"web/README.md": "h1"})


def test_the_deterministic_description_counts_extensions_and_names_notable_files() -> None:
    text = describe_folder(WEB)

    assert text.startswith("Folder with 12 files: 4 .md, 3 .html, 2 .json")
    assert "Notable: README.md, build.mjs, index.html, package.json" in text
    assert "1 secret-like file not read" in text
    assert "AuthKey" not in text


def test_a_capped_listing_says_so() -> None:
    listing = FolderListing("big", ("big/a.html",), total=900)

    assert "listing capped at 1 of 900" in describe_folder(listing)


def test_package_outline_keeps_names_only() -> None:
    text = '{"name": "web", "scripts": {"build": "TOKEN=abc node build.mjs"}, "x": 1}'

    assert package_outline(text) == "name: web; scripts: build"
    assert package_outline("{oops") is None


def test_render_bundle_lists_the_tree_then_files_within_the_budget_without_secrets() -> None:
    files = [BundleFile("web/README.md", "hello " * 10), BundleFile(".env", "SECRET")]

    text = render_bundle(["web/a.html", "web/AuthKey_X.p8"], files, max_bytes=4096, total=5)

    assert "- web/a.html" in text
    assert "AuthKey" not in text
    assert "SECRET" not in text
    assert "### web/README.md" in text
    assert "(1 of 5 files listed)" in text


def test_render_bundle_truncates_to_the_byte_budget() -> None:
    text = render_bundle([], [BundleFile("a.md", "x" * 10_000)], max_bytes=1000)

    assert len(text.encode()) <= 1000

"""Which files may be read or summarized: secrets and binaries never are."""

from __future__ import annotations

import pytest

from herdr_kit.workspace.domain.file_policy import FileClass, classify_path


@pytest.mark.parametrize(
    "path",
    [
        "AuthKey_D88SMGB3Q3.p8",
        "certs/server.pem",
        "server.KEY",
        "store.p12",
        "android/app.keystore",
        "release.jks",
        "cert.pfx",
        ".env",
        ".env.local",
        ".env.example",
        "gcp-credentials.json",
        ".secret.local",
        "client_secret.json",
        "id_rsa",
        "id_rsa.pub",
        "dump.sqlite",
        "local.db",
        "functions/service-account.json",
        "serviceAccountKey.json",
        "acme-prod-firebase-adminsdk-ab12c-0123456789.json",
    ],
)
def test_secret_like_names_are_secrets(path: str) -> None:
    assert classify_path(path) is FileClass.SECRET


@pytest.mark.parametrize("path", ["shots/home.png", "brief.pdf", "assets/font.woff2", "a.zip"])
def test_binary_extensions_are_binary(path: str) -> None:
    assert classify_path(path) is FileClass.BINARY


@pytest.mark.parametrize("path", ["README.md", "notes/todo.txt", "guide.rst", "a.adoc"])
def test_prose_documents_are_summarizable(path: str) -> None:
    assert classify_path(path) is FileClass.SUMMARIZABLE


@pytest.mark.parametrize("path", ["build.mjs", "index.html", "data/x.json", "Makefile"])
def test_other_files_are_plain_text_not_sent_for_summaries(path: str) -> None:
    assert classify_path(path) is FileClass.OTHER


def test_secret_wins_over_extension() -> None:
    assert classify_path("secrets/notes.md") is FileClass.SECRET

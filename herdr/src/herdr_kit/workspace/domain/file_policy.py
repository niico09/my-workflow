"""Which files herdr-init may read, and which may go to an LLM.

Secret-like files are never read, hashed or summarized: they are listed by path only.
The rule is name-based and deliberately broad (``.env.example`` counts): a false
positive costs one missing summary, a false negative leaks a credential.
"""

from __future__ import annotations

from enum import StrEnum
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

SECRET_GLOBS: tuple[str, ...] = (
    "*.p8",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.keystore",
    "*.jks",
    ".env*",
    "*credentials*",
    "*secret*",
    "*service-account*",
    "*serviceaccount*",
    "*firebase-adminsdk*",
    "id_rsa*",
    "*.sqlite",
    "*.sqlite3",
    "*.db",
    "*.dump",
)
"""Globs matched against every lowercased path segment; also the agents' deny list."""

BINARY_EXTENSIONS = frozenset(
    {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tiff", ".heic", ".svgz",
        ".pdf", ".zip", ".gz", ".tgz", ".tar", ".7z", ".rar", ".jar", ".war", ".class",
        ".mp3", ".mp4", ".mov", ".wav", ".webm", ".woff", ".woff2", ".ttf", ".otf", ".eot",
        ".exe", ".dll", ".so", ".dylib", ".bin", ".apk", ".aab", ".ipa", ".psd", ".sketch",
        ".fig", ".docx", ".xlsx", ".pptx", ".odt", ".ods",
    }
)  # fmt: skip
SUMMARIZABLE_EXTENSIONS = frozenset({".md", ".markdown", ".txt", ".rst", ".adoc"})


class FileClass(StrEnum):
    SECRET = "secret"  # noqa: S105 (a category name, not a credential)
    """Never read; listed by path only."""
    BINARY = "binary"
    """Never read; listed by path only."""
    SUMMARIZABLE = "summarizable"
    """Prose: may be read (size-capped) and summarized by an LLM."""
    OTHER = "other"
    """Text that may be hashed locally but is never sent to an LLM."""


def is_secret_path(path: str) -> bool:
    segments = [part.lower() for part in PurePosixPath(path).parts]
    return any(fnmatchcase(part, glob) for part in segments for glob in SECRET_GLOBS)


def classify_path(path: str) -> FileClass:
    if is_secret_path(path):
        return FileClass.SECRET
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in BINARY_EXTENSIONS:
        return FileClass.BINARY
    if suffix in SUMMARIZABLE_EXTENSIONS:
        return FileClass.SUMMARIZABLE
    return FileClass.OTHER

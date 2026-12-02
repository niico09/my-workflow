"""Categories of the parent-level documents herdr-init indexes."""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import PurePosixPath


class DocCategory(StrEnum):
    DEPLOY = "deploy"
    CONFIG = "config"
    EVOLUTIVO = "evolutivo"
    """Evolution of the product: proposals, requirements, roadmaps, surveys."""
    NOTES = "notes"
    OTHER = "other"
    FOLDER = "folder"
    """A non-repo folder of the parent, indexed as one entry (path ends with ``/``)."""
    SECRET = "secret"  # noqa: S105 (a category name, not a credential)
    """Secret-like file: listed by path only, never read."""


_EVOLUTIVO_WORDS = frozenset(
    {
        "evolutivo", "evolutivos", "roadmap", "propuesta", "proposal", "feature", "features",
        "changelog", "relevamiento", "spec", "specs", "specification", "requirements",
        "requerimientos", "rfc",
    }
)  # fmt: skip
_WORDS: tuple[tuple[DocCategory, frozenset[str]], ...] = (
    (
        DocCategory.DEPLOY,
        frozenset({"deploy", "deployment", "release", "publish", "ci", "docker", "k8s", "hosting"}),
    ),
    (DocCategory.EVOLUTIVO, _EVOLUTIVO_WORDS),
    (
        DocCategory.NOTES,
        frozenset(
            {"notes", "notas", "meeting", "meetings", "reunion", "minuta", "todo", "journal"}
        ),
    ),
    (DocCategory.CONFIG, frozenset({"config", "configuration", "settings", "env"})),
)
_CONFIG_SUFFIXES = frozenset({".json", ".yaml", ".yml", ".toml", ".ini", ".conf"})
_SPLIT = re.compile(r"[^a-z0-9]+")


def categorize(path: str) -> DocCategory:
    """The first category whose words appear in the path, else config by suffix, else other."""
    words = set(_SPLIT.split(path.lower()))
    for category, keywords in _WORDS:
        if words & keywords:
            return category
    if PurePosixPath(path).suffix.lower() in _CONFIG_SUFFIXES:
        return DocCategory.CONFIG
    return DocCategory.OTHER

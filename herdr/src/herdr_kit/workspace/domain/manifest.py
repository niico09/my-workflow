"""The parent manifest herdr-init writes to ``<parent>/.herdr/manifest.json``.

:meth:`ParentManifest.to_document` is the on-disk schema (``schema_version`` bumps on
any shape change); :meth:`ParentManifest.from_document` reads the current and the
previous supported versions and raises :class:`ManifestFormatError` for anything else,
so a caller can rebuild instead of trusting a foreign or hand-edited file.

Version history: 1 is the first shape; 2 adds the optional per-repo ``qa`` object
(QA harness metadata), read as ``None`` from a version 1 document.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, cast

from herdr_kit.workspace.domain.classification import Confidence, RepoKind
from herdr_kit.workspace.domain.docs import DocCategory
from herdr_kit.workspace.domain.qa import QaHarness
from herdr_kit.workspace.domain.stack import Commands

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

SCHEMA_VERSION = 2
_READABLE_VERSIONS = frozenset({1, SCHEMA_VERSION})

type Document = dict[str, object]


class ManifestFormatError(Exception):
    """A manifest document has another schema version or an invalid shape."""


class SummarySource(StrEnum):
    LLM = "llm"
    DETERMINISTIC = "deterministic"


@dataclass(frozen=True, slots=True)
class RepoProfile:
    name: str
    path: str
    """Relative to the parent directory."""
    kinds: tuple[RepoKind, ...]
    confidence: Confidence
    evidence: tuple[str, ...]
    stack: tuple[str, ...]
    commands: Commands
    branch: str | None
    base_branch: str | None
    head_sha: str | None
    fingerprint: str
    """Hash of the head sha and the scanned signals; a new one means re-profile."""
    digest_path: str
    """Context digest, relative to the ``.herdr`` folder."""
    digest_source: SummarySource
    qa: QaHarness | None = None
    """Set for QA harness repos: what an E2E step needs to drive them."""


@dataclass(frozen=True, slots=True)
class DocEntry:
    path: str
    category: DocCategory
    summary: str | None
    content_hash: str | None
    """``None`` for files whose content is never read (secrets, binaries)."""
    summary_source: SummarySource | None


@dataclass(frozen=True, slots=True)
class ParentManifest:
    parent: str
    generated_at: str
    repos: tuple[RepoProfile, ...]
    docs: tuple[DocEntry, ...]

    def repo(self, name: str) -> RepoProfile | None:
        return next((r for r in self.repos if r.name == name), None)

    def doc(self, path: str) -> DocEntry | None:
        return next((d for d in self.docs if d.path == path), None)

    def to_document(self) -> Document:
        return {
            "schema_version": SCHEMA_VERSION,
            "parent": self.parent,
            "generated_at": self.generated_at,
            "repos": [_repo_document(r) for r in self.repos],
            "docs": [_doc_document(d) for d in self.docs],
        }

    @classmethod
    def from_document(cls, document: object) -> ParentManifest:
        """Raises :class:`ManifestFormatError` unless ``document`` is a current manifest."""
        try:
            root = _object(document)
            if root.get("schema_version") not in _READABLE_VERSIONS:
                raise ManifestFormatError(
                    f"unsupported schema_version {root.get('schema_version')!r}"
                )
            return cls(
                parent=_str(root["parent"]),
                generated_at=_str(root["generated_at"]),
                repos=tuple(_repo(_object(r)) for r in _list(root["repos"])),
                docs=tuple(_doc(_object(d)) for d in _list(root["docs"])),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ManifestFormatError(f"invalid manifest: {exc}") from exc


def _repo_document(repo: RepoProfile) -> Document:
    return {
        "name": repo.name,
        "path": repo.path,
        "kinds": [k.value for k in repo.kinds],
        "confidence": repo.confidence.value,
        "evidence": list(repo.evidence),
        "stack": list(repo.stack),
        "commands": {
            "dev": repo.commands.dev,
            "test": repo.commands.test,
            "e2e": repo.commands.e2e,
        },
        "branch": repo.branch,
        "base_branch": repo.base_branch,
        "head_sha": repo.head_sha,
        "fingerprint": repo.fingerprint,
        "digest": repo.digest_path,
        "digest_source": repo.digest_source.value,
        "qa": _qa_document(repo.qa) if repo.qa else None,
    }


def _qa_document(qa: QaHarness) -> Document:
    return {"manifests": list(qa.manifests), "up_script": qa.up_script}


def _doc_document(doc: DocEntry) -> Document:
    return {
        "path": doc.path,
        "category": doc.category.value,
        "summary": doc.summary,
        "content_hash": doc.content_hash,
        "summary_source": doc.summary_source.value if doc.summary_source else None,
    }


def _object(value: object) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise TypeError("expected an object")
    return cast("Mapping[str, object]", value)


def _list(value: object) -> list[object]:
    if not isinstance(value, list):
        raise TypeError("expected a list")
    return cast("list[object]", value)


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"expected a string, got {value!r}")
    return value


def _optional[T](value: object, parse: Callable[[object], T]) -> T | None:
    return None if value is None else parse(value)


def _strings(value: object) -> tuple[str, ...]:
    return tuple(_str(item) for item in _list(value))


def _repo(entry: Mapping[str, object]) -> RepoProfile:
    commands = _object(entry["commands"])
    return RepoProfile(
        name=_str(entry["name"]),
        path=_str(entry["path"]),
        kinds=tuple(RepoKind(_str(k)) for k in _list(entry["kinds"])),
        confidence=Confidence(_str(entry["confidence"])),
        evidence=_strings(entry["evidence"]),
        stack=_strings(entry["stack"]),
        commands=Commands(
            dev=_optional(commands.get("dev"), _str),
            test=_optional(commands.get("test"), _str),
            e2e=_optional(commands.get("e2e"), _str),
        ),
        branch=_optional(entry["branch"], _str),
        base_branch=_optional(entry["base_branch"], _str),
        head_sha=_optional(entry["head_sha"], _str),
        fingerprint=_str(entry["fingerprint"]),
        digest_path=_str(entry["digest"]),
        digest_source=SummarySource(_str(entry["digest_source"])),
        qa=_optional(entry.get("qa"), _qa),
    )


def _qa(value: object) -> QaHarness:
    entry = _object(value)
    return QaHarness(_strings(entry["manifests"]), _optional(entry.get("up_script"), _str))


def _doc(entry: Mapping[str, object]) -> DocEntry:
    return DocEntry(
        path=_str(entry["path"]),
        category=DocCategory(_str(entry["category"])),
        summary=_optional(entry.get("summary"), _str),
        content_hash=_optional(entry.get("content_hash"), _str),
        summary_source=_optional(entry.get("summary_source"), lambda v: SummarySource(_str(v))),
    )

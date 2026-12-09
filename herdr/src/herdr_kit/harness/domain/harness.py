"""A harness: named templates with a declared contract, identified by their content.

Templates use :class:`string.Template` syntax (``$name``, ``${name}``, ``$$`` for a
literal dollar), so JSON braces in a prompt need no escaping. Each template declares
its placeholders; text and declaration must agree, and rendering takes exactly those
values. That contract is what lets a harness be edited (or evolved) without code
changes and still fail loudly when an edit drops or invents a value.
"""

from __future__ import annotations

import hashlib
import re
import string
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_DIGEST_LEN = 12


class HarnessError(Exception):
    """A harness is malformed, incomplete, or was asked to render outside its contract."""


@dataclass(frozen=True, slots=True)
class HarnessId:
    """``<name>@<version>+<digest>``: the version a human chose plus the content it has."""

    name: str
    version: str
    digest: str

    def __str__(self) -> str:
        return f"{self.name}@{self.version}+{self.digest}"


class Template:
    """One text with ``$placeholders`` that must match its declared set exactly."""

    __slots__ = ("_template", "name", "placeholders")

    def __init__(self, name: str, text: str, placeholders: frozenset[str]) -> None:
        template = string.Template(text)
        if not template.is_valid():
            raise HarnessError(f"{name}: invalid placeholder syntax (use $$ for a literal $)")
        used = set(template.get_identifiers())
        if undeclared := sorted(used - placeholders):
            raise HarnessError(f"{name}: undeclared placeholder: {', '.join(undeclared)}")
        if unused := sorted(placeholders - used):
            raise HarnessError(f"{name}: declared but unused: {', '.join(unused)}")
        self.name = name
        self.placeholders = placeholders
        self._template = template

    @property
    def text(self) -> str:
        return self._template.template

    def render(self, /, **values: str) -> str:
        """Substitute every declared placeholder; any missing or extra value is an error."""
        if missing := sorted(self.placeholders - values.keys()):
            raise HarnessError(f"{self.name}: missing value for: {', '.join(missing)}")
        if extra := sorted(values.keys() - self.placeholders):
            raise HarnessError(f"{self.name}: unexpected value for: {', '.join(extra)}")
        return self._template.substitute(values)


class Harness:
    """A complete, validated set of templates under one :class:`HarnessId`."""

    __slots__ = ("_templates", "id")

    def __init__(self, harness_id: HarnessId, templates: Mapping[str, Template]) -> None:
        self.id = harness_id
        self._templates = dict(templates)

    def template(self, key: str) -> Template:
        try:
            return self._templates[key]
        except KeyError:
            raise HarnessError(f"{self.id} has no template: {key}") from None

    def render(self, key: str, /, **values: str) -> str:
        return self.template(key).render(**values)

    def require(self, keys: Iterable[str]) -> None:
        """Fail once, naming every template a consumer needs that this harness lacks."""
        if missing := sorted(set(keys) - self._templates.keys()):
            raise HarnessError(f"{self.id}: missing templates: {', '.join(missing)}")


def content_digest(files: Mapping[str, bytes]) -> str:
    """A short sha256 over every file's name and bytes, independent of their order."""
    digest = hashlib.sha256()
    for name in sorted(files):
        data = files[name]
        digest.update(f"{name}\0{len(data)}\0".encode())
        digest.update(data)
    return digest.hexdigest()[:_DIGEST_LEN]


def build_harness(manifest: Mapping[str, object], texts: Mapping[str, str], digest: str) -> Harness:
    """Build a harness from a parsed ``harness.toml`` and the text of its files.

    ``texts`` maps the manifest's relative file paths to their content. One trailing
    newline is dropped from each file, so editors that end files with one do not
    change the rendered prompt.
    """
    name = _required_str(manifest, "name")
    if not _NAME.match(name):
        raise HarnessError(f"harness name must match {_NAME.pattern}: {name!r}")
    version = _required_str(manifest, "version")
    raw_templates = as_table(manifest.get("templates"))
    if raw_templates is None:
        raise HarnessError("harness.toml: [templates] table is required")
    templates: dict[str, Template] = {}
    for key, raw_spec in raw_templates.items():
        spec = as_table(raw_spec)
        if spec is None:
            raise HarnessError(f"template {key}: must be a table")
        file = _required_str(spec, "file", f"template {key}")
        declared = _names(spec.get("placeholders"))
        if declared is None:
            raise HarnessError(f"template {key}: placeholders must be a list of names")
        if file not in texts:
            raise HarnessError(f"template {key}: file not found: {file}")
        text = texts[file].removesuffix("\n")
        templates[key] = Template(key, text, declared)
    return Harness(HarnessId(name, version, digest), templates)


def as_table(value: object) -> dict[str, object] | None:
    """``value`` as a TOML table with string keys, or ``None`` when it is not one."""
    if not isinstance(value, dict):
        return None
    return {str(key): item for key, item in cast("dict[object, object]", value).items()}


def _names(value: object) -> frozenset[str] | None:
    if not isinstance(value, list):
        return None
    items = cast("list[object]", value)
    if not all(isinstance(item, str) for item in items):
        return None
    return frozenset(cast("list[str]", items))


def _required_str(table: Mapping[str, object], key: str, where: str = "harness.toml") -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value:
        raise HarnessError(f"{where}: {key} must be a non-empty string")
    return value

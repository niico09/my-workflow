"""Load a harness from a directory (``harness.toml`` + template files) or the bundled one,
and write a variant of one (``herdr-orq propose``)."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import tomllib
from contextlib import contextmanager
from importlib.resources import as_file, files
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.harness.domain.harness import (
    Harness,
    HarnessError,
    as_table,
    build_harness,
    content_digest,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping


MANIFEST = "harness.toml"
HARNESS_ENV = "HERDR_HARNESS"
"""Environment variable naming a harness directory, used when no option names one."""
_VERSION_LINE = re.compile(r"^(?P<lead>version\s*=\s*).*$", re.MULTILINE)


class HarnessExistsError(HarnessError):
    """The directory a new harness would be written to already exists."""


def load_harness(root: Path) -> Harness:
    """Read and validate the harness at ``root``.

    Raises:
        HarnessError: no manifest, invalid TOML, a file missing or outside ``root``,
            or templates that break their declared contract.
    """
    root = root.expanduser().resolve()
    manifest_path = root / MANIFEST
    try:
        manifest_bytes = manifest_path.read_bytes()
    except OSError as exc:
        raise HarnessError(f"cannot read {manifest_path}: {exc.strerror}") from exc
    try:
        manifest = tomllib.loads(manifest_bytes.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise HarnessError(f"{manifest_path}: invalid TOML: {exc}") from exc
    contents: dict[str, bytes] = {MANIFEST: manifest_bytes}
    for relative in _declared_files(manifest):
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise HarnessError(f"{manifest_path}: {relative} is outside the harness")
        if path.is_file():
            contents[relative] = path.read_bytes()
    texts = {name: data.decode("utf-8") for name, data in contents.items() if name != MANIFEST}
    return build_harness(manifest, texts, content_digest(contents))


def load_builtin_harness() -> Harness:
    """The harness bundled with herdr-kit: the default when none is selected."""
    with as_file(files("herdr_kit.harness").joinpath("builtin")) as root:
        return load_harness(root)


def load_selected_harness(option: str | None, environ: Mapping[str, str]) -> Harness:
    """The harness a command runs with: ``--harness DIR``, else ``$HERDR_HARNESS``,
    else the bundled one. An empty value counts as unset.

    Raises:
        HarnessError: the selected directory is not a valid harness.
    """
    chosen = option or environ.get(HARNESS_ENV)
    return load_harness(Path(chosen)) if chosen else load_builtin_harness()


@contextmanager
def selected_harness_dir(option: str | None, environ: Mapping[str, str]) -> Generator[Path]:
    """The directory of the harness :func:`load_selected_harness` would load, chosen the
    same way; the bundled one is only guaranteed to exist inside the ``with`` block."""
    chosen = option or environ.get(HARNESS_ENV)
    if chosen:
        yield Path(chosen).expanduser().resolve()
        return
    with as_file(files("herdr_kit.harness").joinpath("builtin")) as root:
        yield Path(root).resolve()


def refuse_existing(out: Path) -> None:
    """Raises :class:`HarnessExistsError` when ``out`` exists (a harness is never overwritten)."""
    if out.expanduser().exists():
        raise HarnessExistsError(f"{out} already exists; choose another --out")


def write_harness_variant(
    source: Path, out: Path, *, version: str, texts: Mapping[str, str]
) -> Harness:
    """Write a copy of the harness at ``source`` to ``out`` with ``version`` and the
    templates named in ``texts`` replaced, and return it as loaded from disk.

    The copy is built in a temporary sibling of ``out`` and renamed into place only once
    it loads, so a failure leaves nothing at ``out``.

    Raises:
        HarnessExistsError: ``out`` exists.
        HarnessError: ``out`` is inside ``source``, a key is not a template of the
            source, or the variant does not load (e.g. placeholders that differ).
    """
    source = source.expanduser().resolve()
    out = out.expanduser().resolve()
    refuse_existing(out)
    if out.is_relative_to(source):
        raise HarnessError(f"{out} is inside the source harness {source}")
    manifest_text = (source / MANIFEST).read_text(encoding="utf-8")
    template_files = _template_files(manifest_text)
    if unknown := sorted(texts.keys() - template_files.keys()):
        raise HarnessError(f"{source} has no template: {', '.join(unknown)}")
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=out.parent, prefix=f".{out.name}.", suffix=".tmp"))
    try:
        shutil.copytree(source, staging, dirs_exist_ok=True)
        (staging / MANIFEST).write_text(_with_version(manifest_text, version), encoding="utf-8")
        for key, text in texts.items():
            (staging / template_files[key]).write_text(f"{text}\n", encoding="utf-8")
        harness = load_harness(staging)
        refuse_existing(out)
        staging.rename(out)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return harness


def _template_files(manifest_text: str) -> dict[str, str]:
    try:
        manifest = tomllib.loads(manifest_text)
    except tomllib.TOMLDecodeError as exc:
        raise HarnessError(f"{MANIFEST}: invalid TOML: {exc}") from exc
    found: dict[str, str] = {}
    for key, raw_spec in (as_table(manifest.get("templates")) or {}).items():
        spec = as_table(raw_spec) or {}
        if isinstance(file := spec.get("file"), str):
            found[key] = file
    return found


def _with_version(manifest_text: str, version: str) -> str:
    """The manifest with its top-level ``version`` replaced (before the first table)."""
    head, table, rest = manifest_text.partition("\n[")
    replaced, count = _VERSION_LINE.subn(
        lambda match: f"{match.group('lead')}{json.dumps(version)}", head, count=1
    )
    if not count:
        raise HarnessError(f"{MANIFEST}: no top-level version line to bump")
    return f"{replaced}{table}{rest}"


def _declared_files(manifest: dict[str, object]) -> list[str]:
    found: list[str] = []
    for raw_spec in (as_table(manifest.get("templates")) or {}).values():
        spec = as_table(raw_spec) or {}
        if isinstance(file := spec.get("file"), str):
            found.append(file)
    return found

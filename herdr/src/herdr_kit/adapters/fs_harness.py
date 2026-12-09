"""Load a harness from a directory (``harness.toml`` + template files) or the bundled one."""

from __future__ import annotations

import tomllib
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
    from collections.abc import Mapping


MANIFEST = "harness.toml"
HARNESS_ENV = "HERDR_HARNESS"
"""Environment variable naming a harness directory, used when no option names one."""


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


def _declared_files(manifest: dict[str, object]) -> list[str]:
    found: list[str] = []
    for raw_spec in (as_table(manifest.get("templates")) or {}).values():
        spec = as_table(raw_spec) or {}
        if isinstance(file := spec.get("file"), str):
            found.append(file)
    return found

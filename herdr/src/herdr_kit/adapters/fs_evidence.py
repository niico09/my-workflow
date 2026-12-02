"""Evidence on the filesystem: ``<run dir>/evidence/``, written by copy, never by move."""

from __future__ import annotations

import shutil
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

BINARY_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".webm", ".mp4", ".zip", ".gz", ".pdf"}
)
"""Never rewritten: what a browser run leaves besides text (screenshots, video, traces)."""


class FilesystemEvidence:
    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)

    @property
    def root(self) -> Path:
        return self._root

    def path(self, name: str) -> str:
        target = self._target(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        return str(target)

    def clear(self) -> None:
        """Remove the evidence folder (only its own tree: a symlinked root is refused)."""
        if self._root.is_symlink():
            raise ValueError(f"refusing to clear a symlinked evidence folder: {self._root}")
        if self._root.is_dir():
            shutil.rmtree(self._root)

    def write_text(self, name: str, text: str) -> str:
        Path(self.path(name)).write_text(text, encoding="utf-8")
        return name

    def copy_file(self, source: str, name: str) -> str | None:
        if not Path(source).is_file():
            return None
        shutil.copy2(source, self.path(name))
        return name

    def copy_tree(self, source: str, name: str) -> str | None:
        if not Path(source).is_dir():
            return None
        target = Path(self.path(name))
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target, symlinks=True)
        return name

    def files(self) -> tuple[str, ...]:
        if not self._root.is_dir():
            return ()
        return tuple(
            sorted(
                p.relative_to(self._root).as_posix() for p in self._root.rglob("*") if p.is_file()
            )
        )

    def read_text(self, name: str) -> str | None:
        target = self._target(name)
        if target.is_symlink() or not target.is_file():
            return None
        return target.read_bytes().decode("utf-8", errors="replace")

    def rewrite_texts(self, transform: Callable[[str], str]) -> None:
        if not self._root.is_dir():
            return
        for path in sorted(self._root.rglob("*")):
            if path.is_symlink() or not path.is_file() or path.suffix.lower() in BINARY_SUFFIXES:
                continue
            data = path.read_bytes()
            if b"\0" in data:
                continue
            text = data.decode("utf-8", errors="surrogateescape")
            rewritten = transform(text)
            if rewritten != text:
                path.write_bytes(rewritten.encode("utf-8", errors="surrogateescape"))

    def _target(self, name: str) -> Path:
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise ValueError(f"evidence names are relative paths inside the folder: {name!r}")
        return self._root.joinpath(*relative.parts)

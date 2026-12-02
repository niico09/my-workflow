"""Replace a text file atomically: write a sibling temp file, then rename over it."""

from __future__ import annotations

import os
import tempfile
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def write_atomic(path: Path, text: str) -> None:
    """Readers see the old content or the new one, never a partial write; a failed
    write leaves no temp file behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)  # noqa: PTH105 (atomic rename on the same filesystem)
    except BaseException:
        os.unlink(tmp)  # noqa: PTH108 (the temp file is a plain path string)
        raise

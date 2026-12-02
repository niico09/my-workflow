"""Reading the arm task file."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.task_file import read_task_file
from herdr_kit.flow.domain.errors import TaskFileError

if TYPE_CHECKING:
    from pathlib import Path


def test_returns_the_text_verbatim(tmp_path: Path) -> None:
    path = tmp_path / "task.md"
    path.write_text("# T\n\nbody\n", encoding="utf-8")

    assert read_task_file(str(path)) == "# T\n\nbody\n"


def test_a_directory_is_unreadable(tmp_path: Path) -> None:
    with pytest.raises(TaskFileError, match="cannot read task file"):
        read_task_file(str(tmp_path))


def test_invalid_utf8_is_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "task.md"
    path.write_bytes(b"\xff\xfe")

    with pytest.raises(TaskFileError, match="cannot read task file"):
        read_task_file(str(path))

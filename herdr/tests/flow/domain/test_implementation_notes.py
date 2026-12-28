"""Reading the implementation deviation log of a flow."""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.flow.domain.implementation_notes import (
    NOTES_LIMIT,
    TRUNCATED,
    read_implementation_notes,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_missing_or_blank_notes_read_as_none(tmp_path: Path) -> None:
    assert read_implementation_notes(tmp_path / "implementation-notes.md") is None
    blank = tmp_path / "blank.md"
    blank.write_text(" \n\n\t\n", encoding="utf-8")
    assert read_implementation_notes(blank) is None


def test_notes_are_stripped(tmp_path: Path) -> None:
    path = tmp_path / "implementation-notes.md"
    path.write_text("\n- used a queue instead of a cron\n\n", encoding="utf-8")
    assert read_implementation_notes(path) == "- used a queue instead of a cron"


def test_long_notes_are_capped_with_a_marker(tmp_path: Path) -> None:
    path = tmp_path / "implementation-notes.md"
    path.write_text("x" * (NOTES_LIMIT + 500), encoding="utf-8")
    text = read_implementation_notes(path)
    assert text is not None
    assert text.endswith(TRUNCATED)
    assert len(text) == NOTES_LIMIT + len(TRUNCATED)

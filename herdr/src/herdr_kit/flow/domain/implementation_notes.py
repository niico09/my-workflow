"""The implementation deviation log of a flow: `implementation-notes.md` in its state.

The developer appends a short note whenever it must depart from the task or makes a
non-trivial design or safety decision. The file lives in the flow state directory, never
in the client repo, so the repo stays clean. Gates and the PR delivery prompt read it
when it exists and is not empty; otherwise nothing changes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

NOTES_FILENAME = "implementation-notes.md"
NOTES_LIMIT = 4000
"""Longest notes excerpt copied into a prompt; longer logs are cut with a marker."""

TRUNCATED = "\n[... truncated: read the full file]"


def read_implementation_notes(path: Path, *, limit: int = NOTES_LIMIT) -> str | None:
    """The notes' text, stripped and capped, or `None` when missing, unreadable or blank."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not text:
        return None
    if len(text) > limit:
        text = text[:limit].rstrip() + TRUNCATED
    return text

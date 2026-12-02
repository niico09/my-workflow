"""Read the Markdown task file handed to ``herdr-flow arm --task-file``."""

from __future__ import annotations

from pathlib import Path

from herdr_kit.flow.domain.errors import TaskFileError


def read_task_file(path: str) -> str:
    """The file's text (``~`` expanded), refusing a missing, unreadable or blank file.

    Raises:
        TaskFileError: the file does not exist, cannot be read, or is only whitespace.
    """
    target = Path(path).expanduser()
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise TaskFileError(f"task file not found: {target}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise TaskFileError(f"cannot read task file {target}: {exc}") from exc
    if not text.strip():
        raise TaskFileError(f"task file is empty: {target}")
    return text

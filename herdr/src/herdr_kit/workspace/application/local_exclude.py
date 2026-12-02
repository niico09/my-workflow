"""Keep herdr-init's outputs out of the parent's ``git status``, locally.

When the parent is itself a git work tree, ``.herdr/`` is appended once to the repo's
local exclude file (``git rev-parse --git-path info/exclude``). The shared
``.gitignore`` is never touched: the cache is a personal artifact, not a team decision.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from herdr_kit.workspace.application.ports import ExcludeFile

OUTPUTS_PATTERN = ".herdr/"
_EQUIVALENT = frozenset({".herdr", ".herdr/", "/.herdr", "/.herdr/"})


class ExcludeState(StrEnum):
    NOT_A_REPO = "not_a_repo"
    ADDED = "added"
    PRESENT = "present"


@dataclass(frozen=True, slots=True)
class ExcludeResult:
    state: ExcludeState
    location: str | None


def exclude_outputs(file: ExcludeFile) -> ExcludeResult:
    """Append :data:`OUTPUTS_PATTERN` unless an equivalent line is already there."""
    location = file.location()
    if location is None:
        return ExcludeResult(ExcludeState.NOT_A_REPO, None)
    if any(line.strip() in _EQUIVALENT for line in file.read_lines()):
        return ExcludeResult(ExcludeState.PRESENT, location)
    file.append_line(OUTPUTS_PATTERN)
    return ExcludeResult(ExcludeState.ADDED, location)

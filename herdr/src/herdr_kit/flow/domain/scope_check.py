"""Does the diff stay inside the paths its task declared?

Pure rules for the opt-in gate profile key ``"scope": "warn"``. ``herdr-orq plan`` writes
each task's ``touches`` into the task file as a ``## Touches`` section; the CLI supplies
the paths the candidate really changes. A path outside them is a minor finding, never a
failure: the declaration is a planner's forecast, and a legitimate fix can exceed it.

Tests and prose docs are always in scope, since a plan rarely lists them. Config,
lockfiles and CI are not exempt: an unplanned change there is worth a look.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from herdr_kit.flow.domain.task_sections import section_items
from herdr_kit.flow.domain.tests_gate import is_test

if TYPE_CHECKING:
    from collections.abc import Iterable

MAX_LISTED_PATHS = 20

_TOUCHES_HEADINGS = frozenset({"touches"})
_PROSE_SUFFIXES = frozenset({".md", ".rst", ".adoc"})


def parse_touches(task: str | None) -> tuple[str, ...]:
    """The paths the task declares; empty when it declares none (the flow is exempt)."""
    items = (item.strip("`").strip() for item in section_items(task, _TOUCHES_HEADINGS))
    return tuple(item for item in items if item)


def out_of_scope(paths: Iterable[str], touches: tuple[str, ...]) -> tuple[str, ...]:
    """The changed ``paths`` no touch covers, sorted; empty when nothing was declared.

    A touch covers itself and everything under it, ``.`` covers the whole repo, and a
    touch with ``*`` is a glob where ``**`` crosses folders. A leading ``/`` is the repo root.
    """
    if not touches:
        return ()
    declared = tuple(PurePosixPath(touch.lstrip("/")) for touch in touches)
    return tuple(
        sorted(
            raw
            for raw in paths
            if not _is_exempt(path := PurePosixPath(raw))
            and not any(_covers(touch, path) for touch in declared)
        )
    )


def scope_warning(outside: tuple[str, ...]) -> str | None:
    """The finding for the paths out of scope, or ``None`` when there are none."""
    if not outside:
        return None
    listed = ", ".join(f"`{path}`" for path in outside[:MAX_LISTED_PATHS])
    hidden = len(outside) - MAX_LISTED_PATHS
    more = f" y {hidden} más" if hidden > 0 else ""
    return (
        f"scope check: el diff toca archivos fuera de los `Touches` de la tarea: {listed}{more}. "
        "Aviso informativo: no cambies el diff por esto; explicá el motivo en el PR"
    )


def _is_exempt(path: PurePosixPath) -> bool:
    return is_test(path) or path.suffix.lower() in _PROSE_SUFFIXES


def _covers(touch: PurePosixPath, path: PurePosixPath) -> bool:
    if path.is_relative_to(touch):
        return True
    if "*" not in str(touch):
        return False
    # Brackets are literal folder names (Next.js `[id]`), never character classes.
    pattern = str(touch).replace("[", "[[]")
    return any(candidate.full_match(pattern) for candidate in (path, *path.parents))

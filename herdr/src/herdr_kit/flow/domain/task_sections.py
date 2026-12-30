"""List items under one heading of a task file: the shared parser of its declared data.

A task file is prose for the developer, but some sections (acceptance criteria, touches)
are also read by herdr-flow. Pure parsing: the caller says which headings it wants.
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?(.*\S)\s*$")
_FENCE = re.compile(r"^\s*(?:`{3}|~~~)")


def section_items(task: str | None, headings: Collection[str]) -> tuple[str, ...]:
    """The list items of the first section whose heading is in ``headings``, in order.

    ``headings`` are lowercase, without accents or punctuation. Subsections belong to the
    section, fenced code does not, and the indented continuation lines of an item are
    joined to it. A missing task, section or list gives an empty tuple.
    """
    if not task:
        return ()
    items: list[str] = []
    level: int | None = None
    fenced = False
    for line in task.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        heading = _HEADING.match(line)
        if heading is not None:
            if level is not None and len(heading.group(1)) <= level:
                break
            if level is None and _plain(heading.group(2)) in headings:
                level = len(heading.group(1))
            continue
        if level is None:
            continue
        item = _ITEM.match(line)
        if item is not None:
            items.append(item.group(2).strip())
        elif items and line[:1].isspace() and line.strip():
            items[-1] = f"{items[-1]} {line.strip()}"
    return tuple(items)


def _plain(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text)
    plain = "".join(char for char in plain if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", plain.lower()).strip()

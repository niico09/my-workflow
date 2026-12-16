"""A JSONL file of trace cases (see :mod:`herdr_kit.flow.domain.trace_cases`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.adapters.atomic_file import write_atomic
from herdr_kit.flow.domain.trace_cases import TraceCaseError, dump_case, parse_cases

if TYPE_CHECKING:
    from pathlib import Path

    from herdr_kit.flow.domain.trace_cases import TraceCase


def load_trace_cases(path: Path) -> list[TraceCase]:
    """Raises :class:`TraceCaseError` and ``OSError``."""
    return parse_cases(path.read_text(encoding="utf-8"))


def append_trace_case(path: Path, case: TraceCase) -> None:
    """Add one case, keeping the others as they are. Raises on a duplicate id."""
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if any(known.id == case.id for known in parse_cases(existing)):
        raise TraceCaseError(f"case {case.id!r} already exists in {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, existing + dump_case(case))

"""A JSONL cases file on disk (see :mod:`herdr_kit.evals.domain.review_case`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.adapters.atomic_file import write_atomic
from herdr_kit.evals.domain.review_case import dump_cases, parse_cases

if TYPE_CHECKING:
    from pathlib import Path

    from herdr_kit.evals.domain.review_case import ReviewCase


class JsonlCaseStore:
    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> list[ReviewCase]:
        """Raises :class:`~herdr_kit.evals.domain.review_case.CaseFormatError` and ``OSError``."""
        return parse_cases(self._path.read_text(encoding="utf-8"))

    def save(self, cases: list[ReviewCase]) -> None:
        write_atomic(self._path, dump_cases(cases))

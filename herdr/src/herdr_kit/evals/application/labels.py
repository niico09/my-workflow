"""Confirm or correct the label of one case (the owner's job; nothing here guesses)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.evals.domain.review_case import ReviewCase, relabel

if TYPE_CHECKING:
    from collections.abc import Mapping

    from herdr_kit.evals.application.ports import CaseStore
    from herdr_kit.evals.domain.review_case import Verdict


class UnknownCaseError(LookupError):
    pass


class LabelCases:
    def __init__(self, store: CaseStore) -> None:
        self._store = store

    def cases(self) -> list[ReviewCase]:
        return self._store.load()

    def case(self, case_id: str) -> ReviewCase:
        for case in self._store.load():
            if case.id == case_id:
                return case
        raise UnknownCaseError(f"no case {case_id!r}")

    def confirm(
        self,
        case_id: str,
        verdict: Verdict,
        why: str | None = None,
        notes: Mapping[str, Verdict] | None = None,
    ) -> ReviewCase:
        """Raises :class:`UnknownCaseError`; every other case is written back untouched."""
        cases = self._store.load()
        for index, case in enumerate(cases):
            if case.id == case_id:
                cases[index] = relabel(case, verdict, why, notes)
                self._store.save(cases)
                return cases[index]
        raise UnknownCaseError(f"no case {case_id!r}")

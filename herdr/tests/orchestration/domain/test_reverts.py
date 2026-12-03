"""Revert rate from merged PR titles."""

from __future__ import annotations

from herdr_kit.orchestration.domain.reverts import RevertFigure, revert_rate
from herdr_kit.orchestration.domain.run_report import Rate


def test_a_revert_pr_marks_the_pr_it_names_and_is_not_counted_as_work() -> None:
    titles = ['Revert "feat: add login"', "feat: add login", "fix: typo", "chore: bump"]

    assert revert_rate(titles) == Rate(1, 3)


def test_no_revert_means_zero_of_the_merged() -> None:
    assert revert_rate(["a", "b"]) == Rate(0, 2)


def test_a_revert_naming_nothing_in_the_window_counts_for_nothing() -> None:
    assert revert_rate(['Revert "old change"', "fix: x"]) == Rate(0, 1)


def test_two_prs_with_the_same_title_are_both_reverted() -> None:
    assert revert_rate(['Revert "x"', "x", "x", "y"]) == Rate(2, 3)


def test_nothing_merged_has_no_rate() -> None:
    assert revert_rate([]).ratio is None
    assert revert_rate(['Revert "x"']).ratio is None


def test_the_document_carries_counts_never_titles() -> None:
    figure = RevertFigure(100, rate=revert_rate(['Revert "secret title"', "secret title"]))

    document = figure.to_document()

    assert document == {"window": 100, "reverted": 1, "merged": 1, "rate": 1.0, "error": None}
    assert "secret" not in str(document)


def test_an_unknown_figure_says_why() -> None:
    assert RevertFigure(100, error="gh not found").to_document()["rate"] is None

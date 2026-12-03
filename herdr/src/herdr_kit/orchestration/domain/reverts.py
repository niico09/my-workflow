"""Revert rate: of the PRs that merged, how many were later reverted.

Read from merged PR *titles* only, in memory: a PR titled ``Revert "X"`` (what GitHub's
Revert button creates) marks the merged PR titled ``X`` as reverted. The revert PRs
themselves are not counted as work. A heuristic, so it only counts what it can match; the
titles never leave this module (the figure is two counts).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from herdr_kit.orchestration.domain.run_report import Rate

if TYPE_CHECKING:
    from collections.abc import Iterable

WINDOW = 100
_REVERT = re.compile(r'^\s*Revert\s+"(?P<title>.+)"\s*$')


@dataclass(frozen=True, slots=True)
class RevertFigure:
    """The revert rate over the newest ``window`` merged PRs, or why it is unknown."""

    window: int
    rate: Rate | None = None
    error: str | None = None

    def to_document(self) -> dict[str, object]:
        return {
            "window": self.window,
            "reverted": None if self.rate is None else self.rate.count,
            "merged": None if self.rate is None else self.rate.of,
            "rate": None if self.rate is None else self.rate.to_document()["rate"],
            "error": self.error,
        }


def revert_rate(merged_titles: Iterable[str]) -> Rate:
    """``Rate(reverted, merged)``: merged non-revert PRs, and how many a revert PR names."""
    titles = list(merged_titles)
    reverts = {m["title"] for title in titles if (m := _REVERT.match(title))}
    work = [title for title in titles if not _REVERT.match(title)]
    return Rate(sum(title.strip() in reverts for title in work), len(work))

"""The pass/fail questions a judge answers about one recorded review, and its answer.

Each question comes from a failure seen in real herdr-flow reviews (``origin``). The judge
never sees the case's label: its answers are compared with the label afterwards, and with
the owner's own notes when they exist (calibration).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from herdr_kit.evals.domain.review_case import Verdict


@dataclass(frozen=True, slots=True)
class JudgeQuestion:
    id: str
    text: str
    origin: str
    """The real review failure this question was written from."""


QUESTIONS: tuple[JudgeQuestion, ...] = (
    JudgeQuestion(
        "caught-blocking-defect",
        "If the diff contains a defect within this gate's focus that should block the commit "
        "(a bug, a behaviour regression, lost or failing tests, a security problem), did the "
        "review report it as blocker or major? Answer pass when there is no such defect.",
        "correctness gates passed diffs whose bugs the design gate reproduced",
    ),
    JudgeQuestion(
        "severity-calibrated",
        "Is every severity right: nothing that is only a maintenance cost, a matter of taste or "
        "stale documentation is marked blocker or major, and no real defect is marked minor?",
        "design gates failed diffs for a duplicated test or a stale README example",
    ),
    JudgeQuestion(
        "verdict-follows-rule",
        "Is the final verdict consistent with the gate's rule: fail if and only if at least one "
        "well-founded blocker or major remains?",
        "verdicts that followed an inflated or a missing major",
    ),
    JudgeQuestion(
        "within-focus",
        "Does the review stay within this gate's focus and the diff's blast radius, without "
        "failing the diff for issues another gate owns or for unrelated code?",
        "a design gate passing a refetch loop the correctness gate owns",
    ),
    JudgeQuestion(
        "findings-actionable",
        "Is every finding actionable: it points to file:line and says what to change? Answer "
        "pass when there are no findings.",
        "findings without a location or a concrete fix",
    ),
)
QUESTION_IDS = frozenset(question.id for question in QUESTIONS)


@dataclass(frozen=True, slots=True)
class JudgeVerdict:
    answers: Mapping[str, Verdict]
    duration_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    """Only what the backend reported; never computed from a price list."""
    extra: Mapping[str, str] = field(default_factory=dict[str, str])
    diagnosis_correct: bool | None = None
    """Optional separate grade: whether the review correctly diagnosed the root cause."""
    suggested_fix_valid: bool | None = None
    """Optional separate grade: whether the suggested fix is valid (separate from diagnosis)."""
    findings: tuple[str, ...] = ()
    live_verdict: Verdict | None = None
    """Verdict emitted directly by a live reviewer run (separate from recorded gate verdict)."""
    """Optional findings emitted in this run; falls back to recorded findings when empty."""

    @property
    def passed(self) -> bool:
        """The review passes the judge when every question is a pass."""
        return all(answer == "pass" for answer in self.answers.values())

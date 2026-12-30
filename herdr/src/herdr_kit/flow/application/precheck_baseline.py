"""Find which blocking precheck failures the base of the flow already has."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from herdr_kit.flow.domain.baseline import same_failure

if TYPE_CHECKING:
    from collections.abc import Callable

    from herdr_kit.flow.domain.checks_gate import CheckRunResult, PrecheckOutcome, PreReviewCheck


def _failed(result: CheckRunResult) -> bool:
    return result.timed_out or result.exit_code != 0


def with_pre_existing(
    outcome: PrecheckOutcome, run_on_base: Callable[[PreReviewCheck], CheckRunResult]
) -> PrecheckOutcome:
    """``outcome`` with ``pre_existing`` filled in by running the checks on the base.

    Checks run in their configured order, the passing ones included: a test may need what an
    earlier build leaves, and the candidate's build would make the base fail like the
    candidate. When an earlier check passes on the candidate but not on the base, nothing
    after it can be compared and the search stops. A tests-gate failure (exit 0, too few
    tests) is always the diff's.
    """
    suspects = [r for r in outcome.blocking_failures if _failed(r)]
    found: list[CheckRunResult] = []
    for result in outcome.results:
        if not suspects:
            break
        base = run_on_base(result.check)
        if _failed(base) and not _failed(result):
            break
        if result in suspects:
            suspects.remove(result)
            if same_failure(result, base):
                found.append(result)
    return replace(outcome, pre_existing=tuple(found))

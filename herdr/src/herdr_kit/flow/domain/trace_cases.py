"""Trace cases: a flow's events and what the checks must say about them.

One JSON object per line. ``source`` is ``synthetic`` (public fixtures, invented) or ``local``
(a real flow turned into a regression case, kept in the git-ignored ``evals/local/``). A case
holds metadata-only events (the same closed vocabulary as ``events.jsonl``), an optional
budget and ``expect``: the status each listed check must give. Running the checks and
comparing with ``expect`` is how a manual fix becomes a case that keeps passing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from herdr_kit.flow.domain.events import FlowEvent, parse_line
from herdr_kit.flow.domain.trace_checks import CHECK_IDS, Budget, CheckResult, Status, run_checks

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

SCHEMA_VERSION = 1


class TraceCaseError(ValueError):
    """A trace cases file that is not valid JSONL of trace cases."""


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CaseBudget(_Model):
    max_commands: int = Field(ge=1, le=1_000_000)
    max_tokens: int = Field(ge=1, le=10_000_000_000)


class TraceCase(_Model):
    schema_version: Literal[1]
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    source: Literal["synthetic", "local"]
    note: str = Field(default="", max_length=400)
    budget: CaseBudget | None = None
    events: tuple[dict[str, str | int], ...]
    expect: dict[str, Status] = Field(min_length=1)

    def flow_events(self) -> list[FlowEvent]:
        """Raises :class:`TraceCaseError` for an event outside the vocabulary."""
        parsed: list[FlowEvent] = []
        for number, document in enumerate(self.events, start=1):
            event = parse_line(json.dumps(document))
            if event is None:
                raise TraceCaseError(f"case {self.id!r}: event {number} is not a valid event")
            parsed.append(event)
        return parsed


def parse_cases(text: str) -> list[TraceCase]:
    """Raises :class:`TraceCaseError` naming the line of the first invalid case."""
    cases: list[TraceCase] = []
    seen: set[str] = set()
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = TraceCase.model_validate(json.loads(line))
        except (ValueError, ValidationError) as exc:
            first = str(exc).splitlines()[0][:200]
            raise TraceCaseError(f"line {number}: not a trace case ({first})") from exc
        unknown = sorted(set(case.expect) - set(CHECK_IDS))
        if unknown:
            raise TraceCaseError(f"line {number}: unknown check(s) in expect: {', '.join(unknown)}")
        if case.id in seen:
            raise TraceCaseError(f"line {number}: duplicate case id {case.id!r}")
        seen.add(case.id)
        try:
            case.flow_events()
        except TraceCaseError as exc:
            raise TraceCaseError(f"line {number}: {exc}") from exc
        cases.append(case)
    return cases


def dump_case(case: TraceCase) -> str:
    return case.model_dump_json(exclude_none=True) + "\n"


def case_from_events(
    case_id: str,
    events: Sequence[FlowEvent],
    expect: dict[str, Status],
    *,
    note: str = "",
    source: Literal["synthetic", "local"] = "local",
) -> TraceCase:
    documents = tuple(json.loads(event.to_line()) for event in events)
    return TraceCase(
        schema_version=1, id=case_id, source=source, note=note, events=documents, expect=expect
    )


@dataclass(frozen=True, slots=True)
class CaseOutcome:
    case: TraceCase
    results: tuple[CheckResult, ...]
    mismatches: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.mismatches


def verify_case(case: TraceCase) -> CaseOutcome:
    """Run every check on the case's events and compare the listed ones with ``expect``."""
    budget = (
        Budget(case.budget.max_commands, case.budget.max_tokens)
        if case.budget is not None
        else Budget()
    )
    results = run_checks(case.flow_events(), budget)
    by_check = {result.check: result for result in results}
    mismatches = tuple(
        f"{check}: expected {wanted}, got {by_check[check].status} ({by_check[check].detail})"
        for check, wanted in case.expect.items()
        if by_check[check].status != wanted
    )
    return CaseOutcome(case, results, mismatches)


def verify_cases(cases: Iterable[TraceCase]) -> list[CaseOutcome]:
    return [verify_case(case) for case in cases]

"""Deterministic checks over one flow's ``events.jsonl``: pytest-style, no model involved.

Each check reads the closed-vocabulary events (see :mod:`herdr_kit.flow.domain.events`) and
answers ``pass``, ``fail`` or ``n/d`` (no data: the events do not carry what the check needs,
which is not the same as a failure). Nothing is guessed: a check that cannot tell says so.

* ``tests-before-ready``: every ``review pass`` (the flow declares the diff ready) is preceded,
  since the previous declaration, by a ``tests`` event that is ``ok`` or ``waived``; every
  ``round sent`` (a drain) by some ``tests`` event, including a ``fail``. Needs the gate
  profile ``"tests": "required"`` (see :mod:`herdr_kit.flow.domain.tests_gate`).
* ``clean-worktree-on-close``: the last ``worktree`` event, written when a delivery is
  accepted, says ``git status --porcelain`` was clean.
* ``no-permission-escalation``: no ``review`` event is ``blocked``. That is the one event the
  flow writes when a gate stops and waits for a human to confirm something in its pane (a
  command the agent could not run on its own); events record nothing finer about permissions.
* ``command-budget``: the flow recorded at most ``max_commands`` events (each event is one
  command or watcher action: a post, a verdict, a gate prompt, a round...).
* ``token-budget``: the events that report tokens add up to at most ``max_tokens``.
  TODO: herdr reports no tokens for gates or rounds today, so this is ``n/d`` until a backend
  does; the limit then applies without any change here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from herdr_kit.flow.domain.events import FlowEvent

type Status = Literal["pass", "fail", "n/d"]

TESTS_BEFORE_READY: Final = "tests-before-ready"
CLEAN_WORKTREE: Final = "clean-worktree-on-close"
NO_ESCALATION: Final = "no-permission-escalation"
COMMAND_BUDGET: Final = "command-budget"
TOKEN_BUDGET: Final = "token-budget"  # noqa: S105 (a check id, not a secret)
CHECK_IDS: Final = (TESTS_BEFORE_READY, CLEAN_WORKTREE, NO_ESCALATION, COMMAND_BUDGET, TOKEN_BUDGET)

DEFAULT_MAX_COMMANDS: Final = 200
DEFAULT_MAX_TOKENS: Final = 1_000_000
_PROVEN = frozenset({"ok", "waived"})
_RAN = frozenset({"ok", "waived", "fail"})


@dataclass(frozen=True, slots=True)
class Budget:
    max_commands: int = DEFAULT_MAX_COMMANDS
    max_tokens: int = DEFAULT_MAX_TOKENS


@dataclass(frozen=True, slots=True)
class CheckResult:
    check: str
    status: Status
    detail: str

    def to_document(self) -> dict[str, str]:
        return {"check": self.check, "status": self.status, "detail": self.detail}


def _result(check: str, status: Status, detail: str) -> CheckResult:
    return CheckResult(check, status, detail)


def check_tests_before_ready(events: Sequence[FlowEvent], budget: Budget) -> CheckResult:
    del budget
    if not any(e.action == "tests" and e.result in _RAN for e in events):
        return _result(
            TESTS_BEFORE_READY,
            "n/d",
            "no tests events (gate_profiles.<gate>.tests = required would write them)",
        )
    window: list[str] = []
    declared = 0
    missing: list[str] = []
    for number, event in enumerate(events, start=1):
        ready = event.action == "review" and event.result == "pass"
        drain = event.action == "round" and event.result == "sent"
        if event.action == "tests" and event.result in _RAN:
            window.append(event.result)
        elif ready or drain:
            declared += 1
            proven = any(r in _PROVEN for r in window) if ready else bool(window)
            if not proven:
                missing.append(f"#{number} {event.action} {event.result}")
            window = []
        elif event.action in {"arm", "reset"}:
            window = []
    if declared == 0:
        return _result(TESTS_BEFORE_READY, "n/d", "nothing was declared ready or drained")
    if missing:
        return _result(
            TESTS_BEFORE_READY, "fail", f"no tests evidence before: {', '.join(missing)}"
        )
    return _result(TESTS_BEFORE_READY, "pass", f"{declared} stage(s), each after a test run")


def check_clean_worktree(events: Sequence[FlowEvent], budget: Budget) -> CheckResult:
    del budget
    closes = [e for e in events if e.action == "worktree"]
    if not closes:
        return _result(CLEAN_WORKTREE, "n/d", "no worktree event (the flow never closed)")
    if closes[-1].result == "ok":
        return _result(CLEAN_WORKTREE, "pass", "git status --porcelain was clean at close")
    return _result(CLEAN_WORKTREE, "fail", "git status --porcelain was not clean at close")


def check_no_escalation(events: Sequence[FlowEvent], budget: Budget) -> CheckResult:
    del budget
    if not any(e.action in {"review", "gate"} for e in events):
        return _result(NO_ESCALATION, "n/d", "no gate ever ran")
    blocked = [
        n for n, e in enumerate(events, start=1) if e.action == "review" and e.result == "blocked"
    ]
    if blocked:
        where = ", ".join(f"#{n}" for n in blocked)
        return _result(
            NO_ESCALATION, "fail", f"a gate stopped waiting for a human to confirm ({where})"
        )
    return _result(NO_ESCALATION, "pass", "no gate waited for a human")


def check_command_budget(events: Sequence[FlowEvent], budget: Budget) -> CheckResult:
    if not events:
        return _result(COMMAND_BUDGET, "n/d", "no events")
    count = len(events)
    status: Status = "pass" if count <= budget.max_commands else "fail"
    return _result(COMMAND_BUDGET, status, f"{count} event(s), budget {budget.max_commands}")


def check_token_budget(events: Sequence[FlowEvent], budget: Budget) -> CheckResult:
    reported = [
        (e.input_tokens or 0) + (e.output_tokens or 0)
        for e in events
        if e.input_tokens is not None or e.output_tokens is not None
    ]
    if not reported:
        return _result(TOKEN_BUDGET, "n/d", "no event reports tokens yet")
    total = sum(reported)
    status: Status = "pass" if total <= budget.max_tokens else "fail"
    return _result(TOKEN_BUDGET, status, f"{total} token(s), budget {budget.max_tokens}")


CHECKS: Final[dict[str, Callable[[Sequence[FlowEvent], Budget], CheckResult]]] = {
    TESTS_BEFORE_READY: check_tests_before_ready,
    CLEAN_WORKTREE: check_clean_worktree,
    NO_ESCALATION: check_no_escalation,
    COMMAND_BUDGET: check_command_budget,
    TOKEN_BUDGET: check_token_budget,
}


def run_checks(
    events: Sequence[FlowEvent], budget: Budget | None = None
) -> tuple[CheckResult, ...]:
    limits = budget or Budget()
    return tuple(check(events, limits) for check in CHECKS.values())

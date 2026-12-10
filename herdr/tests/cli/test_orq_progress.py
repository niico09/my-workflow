"""One stderr line per journal event, so a long herdr-orq command shows what it is doing."""

from __future__ import annotations

import re

import pytest

from herdr_kit.cli.orq_progress import progress_line, stderr_progress
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.orchestration.domain.run import RunId

AT = "2026-12-10T17:35:47.131223+00:00"
SECRET = "ANTHROPIC_API_KEY=sk-abcdefghijklmnopqrstuvwx"  # noqa: S105 (a fake secret)


def line(kind: str, **detail: str) -> str:
    return progress_line(JournalEntry(AT, kind, detail))


@pytest.mark.parametrize(
    ("kind", "detail", "message"),
    [
        ("transition", {"from": "planning", "to": "planned"}, "phase planning -> planned"),
        ("task_status", {"task": "t1", "from": "pending", "to": "armed"}, "t1: pending -> armed"),
        (
            "task_round",
            {"task": "t1", "round": "2", "state": "developing", "final": "no"},
            "t1: round 2 (developing)",
        ),
        (
            "agent_call",
            {"role": "planner", "backend": "claude", "model": "opus", "output_tokens": "6213"},
            "planner answered (claude opus, 6213 output tokens)",
        ),
        ("plan_attempts", {"attempts": "1", "repaired": "no"}, "plan ready after 1 attempt(s)"),
        ("planning_failed", {"error": SECRET}, "planning failed"),
        ("verification_started", {}, "verification started"),
        (
            "verification",
            {"verdict": "passed", "report": "/r/report.md"},
            "verification passed: /r/report.md",
        ),
        (
            "impossible",
            {"task": "t1", "path": "/r/IMPOSSIBLE/t1.md"},
            "t1: capped, see /r/IMPOSSIBLE/t1.md",
        ),
        (
            "integration_failed",
            {"cause": "conflict", "detail": SECRET},
            "integration failed (conflict)",
        ),
        ("holder_interrupted", {"pid": "42"}, "holder interrupted"),
    ],
)
def test_each_event_kind_has_a_short_line(kind: str, detail: dict[str, str], message: str) -> None:
    printed = progress_line(JournalEntry(AT, kind, detail))

    assert re.fullmatch(rf"herdr-orq \[\d\d:\d\d:\d\d\] {re.escape(message)}", printed), printed


def test_free_text_is_never_printed_and_identifiers_are_masked() -> None:
    printed = line("task_status", task=SECRET, **{"from": "pending", "to": "armed"})

    assert "sk-" not in printed
    assert "sk-" not in line("planning_failed", error=SECRET)
    assert "sk-" not in line("integration_failed", cause="error", detail=SECRET)


def test_a_missing_field_prints_a_question_mark() -> None:
    assert line("transition").endswith("phase ? -> ?")


def test_a_failing_stderr_never_stops_the_command() -> None:
    def broken(_text: str) -> None:
        raise BrokenPipeError

    on_event = stderr_progress(broken)

    on_event(RunId("20261210-173452-x"), JournalEntry(AT, "transition", {}))  # no raise

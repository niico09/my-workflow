"""One stderr line per journal event, for the herdr-orq commands that work on a run.

``plan``, ``run``, ``resume`` and ``verify`` can take minutes while an LLM plans or the
flows develop; each event their run journals (``events.jsonl``) is echoed as
``herdr-orq [HH:MM:SS] <what happened>`` on stderr, so stdout (and ``--json``) stays as
it was. Only identifiers, states and counts are printed, never error or prompt text, and
every value goes through :func:`mask_secrets`.
"""

from __future__ import annotations

import contextlib
import sys
from datetime import datetime
from typing import TYPE_CHECKING

from herdr_kit.flow.domain.impossible import mask_secrets

if TYPE_CHECKING:
    from collections.abc import Callable

    from herdr_kit.orchestration.domain.journal import JournalEntry
    from herdr_kit.orchestration.domain.run import RunId

PROGRESS_COMMANDS = frozenset({"plan", "run", "resume", "verify"})
_MISSING = "?"


def progress_line(entry: JournalEntry) -> str:
    """``herdr-orq [HH:MM:SS] <message>``, the time in the local timezone."""
    return f"herdr-orq [{_clock(entry.at)}] {_message(entry)}"


def stderr_progress(
    write: Callable[[str], object] | None = None,
) -> Callable[[RunId, JournalEntry], None]:
    """An ``on_event`` callback for :class:`FilesystemRunStore` that prints each line.

    A failing write (``OSError``, e.g. a broken pipe) is ignored: progress is a courtesy,
    the event is already in the journal.
    """
    emit = write or _print_stderr

    def on_event(_run_id: RunId, entry: JournalEntry) -> None:
        # a closed or broken stderr must never stop the run; the journal has the event
        with contextlib.suppress(OSError):
            emit(progress_line(entry))

    return on_event


def _print_stderr(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _message(entry: JournalEntry) -> str:  # noqa: PLR0911 (one branch per event kind)
    def get(key: str) -> str:
        return mask_secrets(entry.detail.get(key) or _MISSING)

    match entry.kind:
        case "transition":
            return f"phase {get('from')} -> {get('to')}"
        case "task_status":
            return f"{get('task')}: {get('from')} -> {get('to')}"
        case "task_round":
            return f"{get('task')}: round {get('round')} ({get('state')})"
        case "agent_call":
            return (
                f"{get('role')} answered ({get('backend')} {get('model')}, "
                f"{get('output_tokens')} output tokens)"
            )
        case "plan_attempts":
            return f"plan ready after {get('attempts')} attempt(s)"
        case "verification":
            return f"verification {get('verdict')}: {get('report')}"
        case "impossible":
            return f"{get('task')}: capped, see {get('path')}"
        case "integration_failed":
            return f"integration failed ({get('cause')})"
        case _:
            return mask_secrets(entry.kind.replace("_", " "))


def _clock(at: str) -> str:
    try:
        return datetime.fromisoformat(at).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return "--:--:--"

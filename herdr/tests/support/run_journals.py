"""Run folders written the way herdr-orq writes them, for the read-only journal commands."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.flow_config_file import load_optional_flow_config
from herdr_kit.adapters.fs_run_store import FilesystemRunStore
from herdr_kit.cli.orq import OrqDependencies
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.orchestration.domain.run import RunId, RunState
from support.orchestration_fakes import (
    FakeFlowGateway,
    FakeNotifier,
    FakeRunHolders,
    ManualClock,
    ScriptedRunners,
    TickingClock,
)

if TYPE_CHECKING:
    from pathlib import Path

T0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
SECRET = "ANTHROPIC_API_KEY=sk-abcdefghijklmnopqrstuvwx"  # noqa: S105 (a fake secret)
Event = tuple[str, dict[str, str]]


def read_only_deps(runners: ScriptedRunners | None = None) -> OrqDependencies:
    """Nothing here is used by the read-only commands: they only read the run journals.

    ``runners`` scripts the LLM for the journal commands that call one (``propose``).
    """
    scripted = runners or ScriptedRunners()
    return OrqDependencies(
        runners=lambda _args: scripted,
        notifier=FakeNotifier(),
        clock=TickingClock(),
        load_config=load_optional_flow_config,
        flows=FakeFlowGateway,
        ticker=ManualClock(),
        environ={},
        interactive=lambda: False,
        ask=lambda _question: "",
        verification=lambda _args: pytest.fail("a read-only command must not verify anything"),
        holders=lambda _run_dir: FakeRunHolders(),
    )


def write_run(parent: Path, slug: str, start: int, *events: Event) -> RunId:
    store = FilesystemRunStore(parent)
    created = T0 + timedelta(minutes=start)
    run_id = RunId.new(created, slug)
    store.create(RunState.start(run_id, str(parent), f"{slug} {SECRET}", None, created))
    for offset, (kind, detail) in enumerate(events):
        at = (created + timedelta(seconds=offset)).isoformat()
        store.append_event(run_id, JournalEntry(at, kind, detail))
    return run_id


def call(harness: str) -> Event:
    return "agent_call", {"role": "planner", "backend": "claude", "harness": harness}

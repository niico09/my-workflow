"""FilesystemRunStore: one directory per run under ``<parent>/.herdr/runs``."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from support.planning_fixtures import plan, task

from herdr_kit.adapters.fs_run_store import FilesystemRunStore
from herdr_kit.orchestration.application.ports import (
    RunExistsError,
    RunNotFoundError,
)
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.orchestration.domain.run import RunEvent, RunId, RunState, RunStateFormatError

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 11, 27, 2, 15, 9, tzinfo=UTC)


def state(slug: str = "favoritos", minute: int = 15) -> RunState:
    now = NOW.replace(minute=minute)
    return RunState.start(RunId.new(now, slug), "/work/Acme", slug, None, now)


def test_create_then_load_round_trips_the_state(tmp_path: Path) -> None:
    store = FilesystemRunStore(tmp_path)
    created = state()

    store.create(created)

    assert store.load(created.run_id) == created
    run_dir = tmp_path / ".herdr" / "runs" / str(created.run_id)
    assert json.loads((run_dir / "state.json").read_text())["phase"] == "planning"


def test_create_refuses_an_existing_run(tmp_path: Path) -> None:
    store = FilesystemRunStore(tmp_path)
    store.create(state())

    with pytest.raises(RunExistsError):
        store.create(state())


def test_load_of_an_unknown_run_says_so(tmp_path: Path) -> None:
    with pytest.raises(RunNotFoundError, match="20261127"):
        FilesystemRunStore(tmp_path).load(state().run_id)


def test_load_of_a_corrupt_state_is_a_format_error(tmp_path: Path) -> None:
    store = FilesystemRunStore(tmp_path)
    created = state()
    store.create(created)
    (tmp_path / ".herdr" / "runs" / str(created.run_id) / "state.json").write_text("{nope")

    with pytest.raises(RunStateFormatError):
        store.load(created.run_id)


def test_save_replaces_atomically_and_leaves_no_temp_file(tmp_path: Path) -> None:
    store = FilesystemRunStore(tmp_path)
    created = state()
    store.create(created)

    store.save(created.advance(RunEvent.PLANNED, NOW))

    run_dir = tmp_path / ".herdr" / "runs" / str(created.run_id)
    assert store.load(created.run_id).phase.value == "planned"
    assert sorted(p.name for p in run_dir.iterdir()) == ["events.jsonl", "state.json"]


def test_events_are_appended_one_json_line_each(tmp_path: Path) -> None:
    store = FilesystemRunStore(tmp_path)
    created = state()
    store.create(created)

    store.append_event(created.run_id, JournalEntry(NOW.isoformat(), "transition", {"to": "x"}))
    store.append_event(created.run_id, JournalEntry(NOW.isoformat(), "backend_switch", {}))

    lines = (tmp_path / ".herdr" / "runs" / str(created.run_id) / "events.jsonl").read_text()
    kinds = [json.loads(line)["kind"] for line in lines.splitlines()]
    assert kinds == ["created", "transition", "backend_switch"]
    assert [e.kind for e in store.events(created.run_id)] == kinds


def test_list_ids_sorts_by_creation_and_ignores_foreign_dirs(tmp_path: Path) -> None:
    store = FilesystemRunStore(tmp_path)
    late, early = state("b", minute=40), state("a", minute=5)
    store.create(late)
    store.create(early)
    (tmp_path / ".herdr" / "runs" / "not-a-run").mkdir()

    assert store.list_ids() == [early.run_id, late.run_id]


def test_list_ids_of_a_parent_without_runs_is_empty(tmp_path: Path) -> None:
    assert FilesystemRunStore(tmp_path).list_ids() == []


def test_a_saved_plan_writes_plan_contract_and_task_files(tmp_path: Path) -> None:
    store = FilesystemRunStore(tmp_path)
    created = state()
    store.create(created)
    saved = plan(task("api"), task("screen", "acme-fe", depends_on=("api",)), contract="GET /x")

    name = store.save_plan(created.run_id, saved)

    run_dir = tmp_path / ".herdr" / "runs" / str(created.run_id)
    assert name == "plan.json"
    assert store.load_plan(created.run_id) == saved
    assert (run_dir / "contract.md").read_text() == "GET /x\n"
    assert "Implement api." in (run_dir / "tasks" / "api.md").read_text()
    assert "GET /x" in (run_dir / "tasks" / "screen.md").read_text()


def test_a_replan_drops_files_of_tasks_and_contract_that_are_gone(tmp_path: Path) -> None:
    store = FilesystemRunStore(tmp_path)
    created = state()
    store.create(created)
    store.save_plan(created.run_id, plan(task("old"), contract="GET /x"))

    store.save_plan(created.run_id, plan(task("new")))

    run_dir = tmp_path / ".herdr" / "runs" / str(created.run_id)
    assert sorted(p.name for p in (run_dir / "tasks").iterdir()) == ["new.md"]
    assert not (run_dir / "contract.md").exists()


def test_load_plan_before_planning_is_none(tmp_path: Path) -> None:
    store = FilesystemRunStore(tmp_path)
    created = state()
    store.create(created)

    assert store.load_plan(created.run_id) is None


def test_the_report_is_written_next_to_the_state(tmp_path: Path) -> None:
    store = FilesystemRunStore(tmp_path)
    run_id = RunId("20261127-021509-favoritos")

    path = store.write_report(run_id, "# QA Run\n")

    assert path == str(tmp_path / ".herdr" / "runs" / str(run_id) / "report.md")
    assert (tmp_path / ".herdr" / "runs" / str(run_id) / "report.md").read_text() == "# QA Run\n"


def test_write_impossible_puts_the_file_under_the_run_and_returns_its_path(tmp_path: Path) -> None:
    store = FilesystemRunStore(tmp_path)
    created = state()
    store.create(created)

    path = store.write_impossible(created.run_id, "t1", "# IMPOSSIBLE\n")

    expected = tmp_path / ".herdr" / "runs" / str(created.run_id) / "IMPOSSIBLE" / "t1.md"
    assert path == str(expected)
    assert expected.read_text(encoding="utf-8") == "# IMPOSSIBLE\n"


def test_on_event_sees_each_entry_after_it_is_journaled(tmp_path: Path) -> None:
    seen: list[tuple[RunId, JournalEntry, int]] = []
    store = FilesystemRunStore(tmp_path)
    first = state()
    store.create(first)

    def on_event(run_id: RunId, entry: JournalEntry) -> None:
        seen.append((run_id, entry, len(store.events(run_id))))

    watched = FilesystemRunStore(tmp_path, on_event=on_event)
    entry = JournalEntry("2026-12-10T10:00:00+00:00", "transition", {"from": "a", "to": "b"})
    watched.append_event(first.run_id, entry)

    assert seen == [(first.run_id, entry, 2)]  # "created", then this entry
    assert store.events(first.run_id)[-1] == entry

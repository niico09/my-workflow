"""FilesystemFlowState: the on-disk layout herdr-flow and its waiters share."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.fs_flow_state import (
    FilesystemFlowState,
    FilesystemFlowStore,
    read_flow_events,
)
from herdr_kit.flow.domain.errors import CorruptStateError
from herdr_kit.flow.domain.events import InvalidEventError

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def state(tmp_path: Path) -> FilesystemFlowState:
    return FilesystemFlowStore(tmp_path).for_key("demo@feat")


def test_a_fresh_flow_reads_as_empty(state: FilesystemFlowState) -> None:
    assert state.round() == 0
    assert state.reviewed_round() == -1
    assert state.pending_count() == 0
    assert state.pr_url() is None
    assert not state.awaiting_pr()
    assert state.processed_hash() is None
    assert state.verdict("qa", "0" * 16) is None
    assert state.task() is None
    assert not state.contract_sent()
    assert not state.root.exists()


def test_rounds_round_trip_as_text_lines(state: FilesystemFlowState) -> None:
    state.set_round(2)
    state.set_reviewed_round(1)

    assert (state.round(), state.reviewed_round()) == (2, 1)
    assert state.round_file.read_text(encoding="utf-8") == "2\n"


def test_a_corrupt_round_names_the_file(state: FilesystemFlowState) -> None:
    state.root.mkdir(parents=True)
    state.round_file.write_text("two\n", encoding="utf-8")

    with pytest.raises(CorruptStateError, match="round: not an integer"):
        state.round()


def test_pending_lists_only_markdown_files_sorted(state: FilesystemFlowState) -> None:
    state.ensure()
    for name in ("review-2.md", "qa-1.md", "notes.txt"):
        (state.inbox / name).write_text("x", encoding="utf-8")

    assert [path.name for path in state.pending()] == ["qa-1.md", "review-2.md"]
    assert state.pending_count() == 2


def test_delivery_and_review_markers_are_read_stripped(state: FilesystemFlowState) -> None:
    state.verdict_dir.mkdir(parents=True)
    state.pr_file.write_text("https://example.invalid/pr/1\n", encoding="utf-8")
    state.processed_file.write_text("abc\n", encoding="utf-8")
    state.awaiting_file.write_text("1\n", encoding="utf-8")
    (state.verdict_dir / "qa.abc").write_text("pass\n", encoding="utf-8")

    assert state.pr_url() == "https://example.invalid/pr/1"
    assert state.processed_hash() == "abc"
    assert state.awaiting_pr()
    assert state.verdict("qa", "abc") == "pass"


def test_task_is_stored_verbatim_and_cleared_with_none(state: FilesystemFlowState) -> None:
    state.save_task("# Task\n\nDo it.\n")

    assert state.task_file.read_text(encoding="utf-8") == "# Task\n\nDo it.\n"
    assert state.task() == "# Task\n\nDo it."
    state.save_task(None)
    assert state.task() is None


def test_contract_marker(state: FilesystemFlowState) -> None:
    state.mark_contract_sent()

    assert state.contract_sent()
    assert state.contract_file.read_text(encoding="utf-8") == "1\n"


def test_a_held_lock_is_refused(state: FilesystemFlowState) -> None:
    first = state.lock()
    assert first is not None
    try:
        assert state.lock() is None
    finally:
        first.close()
    second = state.lock()
    assert second is not None
    second.close()


def test_a_key_with_a_slash_nests_directories(tmp_path: Path) -> None:
    state = FilesystemFlowStore(tmp_path).for_key("demo@feat/x")

    assert state.root == tmp_path / "demo@feat" / "x"


def test_a_delivery_issue_is_recorded_once_and_cleared_by_accepting_the_pr(
    state: FilesystemFlowState,
) -> None:
    state.awaiting_file.parent.mkdir(parents=True, exist_ok=True)
    state.awaiting_file.write_text("1\n", encoding="utf-8")

    assert state.delivery_issue() is None
    assert state.save_delivery_issue("falta la key") is True
    assert state.save_delivery_issue("falta la key") is False
    assert state.delivery_issue() == "falta la key"

    state.accept_delivery("https://example.invalid/pr/1")

    assert state.accepted_delivery() == "https://example.invalid/pr/1"
    assert state.delivery_issue() is None
    assert not state.awaiting_pr()


def test_events_are_appended_and_read_back_in_order(state: FilesystemFlowState) -> None:
    state.record_event("flow", "round", "sent", 1)
    state.record_event("owner", "reset", "ok")

    assert [(e.actor, e.action, e.result, e.round) for e in state.events()] == [
        ("flow", "round", "sent", 1),
        ("owner", "reset", "ok", None),
    ]


def test_a_foreign_line_in_the_event_file_is_ignored(state: FilesystemFlowState) -> None:
    state.record_event("flow", "round", "sent", 1)
    with state.events_file.open("a", encoding="utf-8") as handle:
        handle.write("garbage\n")
    state.record_event("flow", "cap", "capped", 2)

    assert [e.action for e in state.events()] == ["round", "cap"]


def test_read_flow_events_collects_every_flow_including_nested_keys(tmp_path: Path) -> None:
    store = FilesystemFlowStore(tmp_path)
    store.for_key("demo@a").record_event("flow", "round", "sent", 1)
    store.for_key("demo/nested").record_event("owner", "arm", "ok")
    store.for_key("quiet").ensure()

    logs = read_flow_events(tmp_path)

    assert sorted(logs) == ["demo/nested", "demo@a"]
    assert read_flow_events(tmp_path / "missing") == {}


def test_an_event_outside_the_vocabulary_is_a_programming_error_not_a_silent_skip(
    state: FilesystemFlowState,
) -> None:
    with pytest.raises(InvalidEventError):
        state.record_event("flow", "teleport", "ok")

    assert state.events() == []

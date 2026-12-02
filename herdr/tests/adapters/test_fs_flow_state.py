"""FilesystemFlowState: the on-disk layout herdr-flow and its waiters share."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState, FilesystemFlowStore
from herdr_kit.flow.domain.errors import CorruptStateError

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

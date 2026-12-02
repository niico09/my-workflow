"""Run ids, the run phase machine and the persisted run state."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from herdr_kit.orchestration.domain.run import (
    REVERIFIABLE,
    TERMINAL_PHASES,
    TRANSITIONS,
    IllegalTransition,
    RunEvent,
    RunId,
    RunPhase,
    RunState,
    RunStateFormatError,
    TaskRecord,
    advance,
)
from herdr_kit.orchestration.domain.schedule import TaskStatus

NOW = datetime(2026, 11, 27, 2, 15, 9, tzinfo=UTC)


def new_state() -> RunState:
    return RunState.start(
        RunId.new(NOW, "Agregar favoritos"), "/work/Acme", "Agregar favoritos", "ACME-1", NOW
    )


def test_a_run_id_is_sortable_and_names_the_task() -> None:
    run_id = RunId.new(NOW, "Agregar favoritos de propiedades al listado del home!")

    assert str(run_id) == "20261127-021509-agregar-favoritos-de-pro"
    assert RunId.parse(str(run_id)) == run_id


def test_a_run_id_of_a_task_without_letters_still_has_a_slug() -> None:
    assert str(RunId.new(NOW, "¿¿??")) == "20261127-021509-run"


@pytest.mark.parametrize("text", ["", "../x", "20261127-021509-", "2026-x-y", "a/b"])
def test_a_malformed_run_id_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="run id"):
        RunId.parse(text)


def test_the_happy_path_walks_every_phase_once() -> None:
    phase = RunPhase.PLANNING
    for event in (
        RunEvent.PLANNED,
        RunEvent.DISPATCH_STARTED,
        RunEvent.DISPATCHED,
        RunEvent.TASKS_READY,
        RunEvent.INTEGRATED,
        RunEvent.VERIFIED,
    ):
        phase = advance(phase, event)

    assert phase is RunPhase.DONE


def test_an_event_that_does_not_apply_is_illegal() -> None:
    with pytest.raises(IllegalTransition, match="planning"):
        advance(RunPhase.PLANNING, RunEvent.VERIFIED)


# The only ways out of a terminal phase: verify a finished run again, re-check a
# failed run's capped/failed tasks after a human decided on them, or cancel a failed
# run (`herdr-orq down --cancel`) so it no longer resumes.
TERMINAL_EXITS = {
    (RunPhase.DONE, RunEvent.REVERIFY): RunPhase.INTEGRATING,
    (RunPhase.FAILED, RunEvent.REVERIFY): RunPhase.INTEGRATING,
    (RunPhase.FAILED, RunEvent.REPOLL): RunPhase.WAITING,
    (RunPhase.FAILED, RunEvent.CANCELLED): RunPhase.CANCELLED,
}


@pytest.mark.parametrize("phase", sorted(TERMINAL_PHASES))
def test_terminal_phases_accept_no_event_but_their_explicit_exits(phase: RunPhase) -> None:
    for event in RunEvent:
        if (phase, event) in TERMINAL_EXITS:
            assert advance(phase, event) is TERMINAL_EXITS[phase, event]
            continue
        with pytest.raises(IllegalTransition):
            advance(phase, event)


def test_only_finished_runs_are_verified_again() -> None:
    assert frozenset({RunPhase.DONE, RunPhase.FAILED}) == REVERIFIABLE
    with pytest.raises(IllegalTransition):
        advance(RunPhase.WAITING, RunEvent.REVERIFY)


def _finished(status: TaskStatus) -> RunState:
    records = {"t1": TaskRecord(TaskStatus.PR_OPEN), "t2": TaskRecord(status)}
    state = new_state().with_tasks(records, NOW)
    for event in (RunEvent.PLANNED, RunEvent.DISPATCH_STARTED, RunEvent.DISPATCHED):
        state = state.advance(event, NOW)
    return state.advance(RunEvent.FAILED, NOW)


def test_a_finished_run_with_every_pr_open_is_reopened_for_verification() -> None:
    state = _finished(TaskStatus.PR_OPEN).reverify(NOW)

    assert state.phase is RunPhase.INTEGRATING


def test_a_run_that_failed_before_every_pr_was_open_is_not_reopened() -> None:
    with pytest.raises(IllegalTransition, match="t2 is capped"):
        _finished(TaskStatus.CAPPED).reverify(NOW)


def test_a_failed_run_with_a_capped_task_is_reopened_for_a_re_check() -> None:
    failed = _finished(TaskStatus.CAPPED).with_error("tasks capped or failed: t2", NOW)

    reopened = failed.repoll(NOW)

    assert reopened.phase is RunPhase.WAITING
    assert reopened.error is None
    assert reopened.tasks == failed.tasks


def test_a_run_that_failed_its_verification_has_nothing_to_re_check() -> None:
    with pytest.raises(IllegalTransition, match="no capped or failed task"):
        _finished(TaskStatus.PR_OPEN).repoll(NOW)


def test_only_failed_runs_are_re_checked() -> None:
    with pytest.raises(IllegalTransition):
        advance(RunPhase.DONE, RunEvent.REPOLL)
    with pytest.raises(IllegalTransition):
        advance(RunPhase.WAITING, RunEvent.REPOLL)


@given(st.lists(st.sampled_from(list(RunEvent)), max_size=40))
def test_random_event_sequences_stay_inside_the_table(events: list[RunEvent]) -> None:
    phase = RunPhase.PLANNING
    for event in events:
        before = phase
        try:
            phase = advance(phase, event)
        except IllegalTransition:
            assert (before, event) not in TRANSITIONS
            continue
        assert TRANSITIONS[before, event] is phase
        assert before not in TERMINAL_PHASES or (before, event) in TERMINAL_EXITS


def test_state_transitions_record_when_they_happened() -> None:
    later = datetime(2026, 11, 27, 3, 0, tzinfo=UTC)

    state = new_state().with_plan("plan.json", "claude", later).advance(RunEvent.PLANNED, later)

    assert state.phase is RunPhase.PLANNED
    assert state.plan_file == "plan.json"
    assert state.backend == "claude"
    assert state.updated_at == later.isoformat()
    assert state.created_at == NOW.isoformat()


def test_a_fallback_is_recorded_once_with_its_time() -> None:
    later = datetime(2026, 11, 27, 3, 0, tzinfo=UTC)

    state = new_state().with_fallback("pi", later).with_fallback("pi", NOW)

    assert state.backend == "pi"
    assert state.fallback_activated_at == later.isoformat()


def test_a_state_survives_a_document_round_trip() -> None:
    state = new_state().with_error("boom", NOW).with_fallback("pi", NOW)

    assert RunState.from_document(state.to_document()) == state


def test_a_foreign_state_document_is_refused() -> None:
    with pytest.raises(RunStateFormatError):
        RunState.from_document({"schema_version": 1, "phase": "nope"})


def test_the_run_token_is_the_creation_time() -> None:
    assert RunId.new(NOW, "x").token == "021509"  # noqa: S105 (not a secret)


def test_task_records_survive_a_document_round_trip() -> None:
    records = {
        "t1": TaskRecord(
            TaskStatus.PR_OPEN,
            flow_key="acme-be@acme-1-api",
            agent_suffix="1t1",
            base="main",
            pr_url="https://example.invalid/pr/1",
        ),
        "t2": TaskRecord(TaskStatus.FAILED, detail="herdr is not running"),
        "t3": TaskRecord(),
    }
    state = new_state().with_tasks(records, NOW)

    restored = RunState.from_document(state.to_document())

    assert restored == state
    assert restored.statuses() == {
        "t1": TaskStatus.PR_OPEN,
        "t2": TaskStatus.FAILED,
        "t3": TaskStatus.PENDING,
    }


def test_an_unknown_task_status_is_refused() -> None:
    document = new_state().to_document()
    document["tasks"] = {"t1": {"status": "exploded"}}

    with pytest.raises(RunStateFormatError):
        RunState.from_document(document)

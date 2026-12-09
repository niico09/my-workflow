"""``herdr-orq report`` on runs written to disk the way herdr-orq writes them."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import ANY

import pytest
from support.orchestration_fakes import (
    FakeFlowGateway,
    FakeNotifier,
    FakeRunHolders,
    ManualClock,
    ScriptedRunners,
    TickingClock,
)

from herdr_kit.adapters.flow_config_file import load_optional_flow_config
from herdr_kit.adapters.fs_flow_state import FilesystemFlowStore
from herdr_kit.adapters.fs_run_store import FilesystemRunStore
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.cli.orq import OrqDependencies, main
from herdr_kit.cli.orq_report import MergedTitles, fmt_duration, fmt_rate, run_report
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.orchestration.domain.run import RunId, RunPhase, RunState, TaskRecord
from herdr_kit.orchestration.domain.run_report import Rate
from herdr_kit.orchestration.domain.schedule import TaskStatus
from herdr_kit.planning.domain.plan import Plan, PlannedTask
from herdr_kit.verification.application.ports import GitHostError

if TYPE_CHECKING:
    from pathlib import Path

T0 = datetime(2026, 11, 27, 18, 0, 0, tzinfo=UTC)


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def deps() -> OrqDependencies:
    """Nothing here is used by ``report``: it only reads the run folders."""
    return OrqDependencies(
        runners=lambda _args: ScriptedRunners(),
        notifier=FakeNotifier(),
        clock=TickingClock(),
        load_config=load_optional_flow_config,
        flows=FakeFlowGateway,
        ticker=ManualClock(),
        environ={},
        interactive=lambda: False,
        ask=lambda _question: "",
        verification=lambda _args: pytest.fail("report must not verify anything"),
        holders=lambda _run_dir: FakeRunHolders(),
    )


def report(parent: Path, *argv: str) -> int:
    return main(["report", *argv, "--parent", str(parent)], deps())


def write_run(parent: Path, slug: str, start: float, *, capped: bool = False) -> RunId:
    """A run that planned, dispatched one task and was verified twice (first failed)."""
    store = FilesystemRunStore(parent)
    run_id = RunId.new(at(start), slug)
    state = RunState.start(run_id, str(parent), f"{slug} task", "ACME-1", at(start))
    store.create(state)
    plan = Plan(
        scope="scope",
        tasks=(PlannedTask(id="t1", repo="acme-be", branch="b-t1", title="t1", body="body"),),
    )
    store.save_plan(run_id, plan)

    def log(minutes: float, kind: str, **detail: str) -> None:
        store.append_event(run_id, JournalEntry(at(start + minutes).isoformat(), kind, detail))

    def move(minutes: float, source: str, target: str) -> None:
        log(minutes, "transition", **{"from": source, "to": target})

    move(1, "planning", "planned")
    move(2, "planned", "dispatching")
    log(2, "task_status", task="t1", **{"from": "pending", "to": "armed"})
    move(3, "dispatching", "waiting")
    if capped:
        log(
            20, "task_status", task="t1", **{"from": "armed", "to": "capped"},
            detail="round cap reached (round 2): a human decides",
        )  # fmt: skip
        move(20, "waiting", "failed")
        log(60, "repoll", rechecked="t1", moved="t1")
        move(60, "failed", "waiting")
    log(
        62, "task_status", task="t1", **{"from": "armed", "to": "pr_open"}, pr_url="https://gh/pr/1"
    )
    move(62, "waiting", "integrating")
    log(62, "verification_started")
    move(63, "integrating", "verifying")
    log(70, "guard", verdict="passed", rounds="draft passed; repair passed")
    move(70, "verifying", "failed")
    log(70, "verification", verdict="failed")
    move(90, "failed", "integrating")
    log(90, "verification_started")
    move(91, "integrating", "verifying")
    log(100, "guard", verdict="passed", rounds="draft passed")
    move(100, "verifying", "done")
    log(100, "verification", verdict="passed")

    done = replace(
        store.load(run_id),
        phase=RunPhase.DONE,
        backend="claude",
        tasks={
            "t1": TaskRecord(
                status=TaskStatus.PR_OPEN, flow_key="acme-be@b-t1", pr_url="https://gh/pr/1"
            )
        },
    )
    store.save(done)
    return run_id


def test_report_of_a_run_prints_phases_tasks_and_verification(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id = write_run(tmp_path, "primero", 0, capped=True)

    assert report(tmp_path, str(run_id)) == EXIT_OK

    out = capsys.readouterr().out
    assert f"run {run_id}" in out
    assert "final phase: done   backend: claude" in out
    assert "planning     1m 00s" in out
    assert "valid first time: n/d" in out
    assert "capped x1 (round 2)" in out
    assert "#1  failed" in out
    assert "#2  passed" in out
    assert "E2E repair used: yes" in out
    assert "E2E repair used: no" in out
    assert "first attempt passed: no" in out
    assert "repoll x1" in out


def test_report_without_arguments_is_the_newest_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_run(tmp_path, "viejo", 0)
    newest = write_run(tmp_path, "nuevo", 600)

    assert report(tmp_path) == EXIT_OK

    assert f"run {newest}" in capsys.readouterr().out


def test_report_json_carries_nulls_for_what_the_journal_does_not_say(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id = write_run(tmp_path, "json", 0)

    assert report(tmp_path, str(run_id), "--json") == EXIT_OK

    document = json.loads(capsys.readouterr().out)
    assert document["run_id"] == str(run_id)
    assert document["final_phase"] == "done"
    assert document["planning"] == {"failures": 0, "attempts": None, "repaired": None}
    assert document["tasks"][0]["rounds_at_cap"] is None
    assert document["verification"]["first_attempt_passed"] is False
    assert document["verification"]["last_report_conflict"] is None
    assert document["phase_s"]["planning"] == 60.0


def test_report_all_prints_one_line_per_run_and_the_aggregates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = write_run(tmp_path, "uno", 0, capped=True)
    second = write_run(tmp_path, "dos", 600)

    assert report(tmp_path, "--all") == EXIT_OK

    out = capsys.readouterr().out
    assert str(first) in out
    assert str(second) in out
    assert "aggregate over 2 run(s):" in out
    assert "done: 2/2 (100%)" in out
    assert "capped at least once: 1/2 (50%)" in out
    assert "first attempt passed: 0/2 (0%)" in out
    assert "plan repaired n/d" in out
    assert "not in the journal (n/d above):" in out


def test_report_last_takes_the_newest_runs_and_json_has_runs_and_aggregate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_run(tmp_path, "uno", 0)
    middle = write_run(tmp_path, "dos", 600)
    newest = write_run(tmp_path, "tres", 1200)

    assert report(tmp_path, "--last", "2", "--json") == EXIT_OK

    document = json.loads(capsys.readouterr().out)
    assert [run["run_id"] for run in document["runs"]] == [str(middle), str(newest)]
    assert document["aggregate"]["runs"] == 2
    assert document["aggregate"]["planning"]["repaired"] == {"count": 0, "of": 0, "rate": None}
    assert document["skipped"] == {}


def test_a_corrupt_run_is_skipped_by_all_and_an_error_for_its_own_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = write_run(tmp_path, "bueno", 0)
    bad = write_run(tmp_path, "roto", 600)
    store = FilesystemRunStore(tmp_path)
    (store.run_dir(bad) / "state.json").write_text("{ not json", encoding="utf-8")

    assert report(tmp_path, "--all", "--json") == EXIT_OK
    document = json.loads(capsys.readouterr().out)
    assert [run["run_id"] for run in document["runs"]] == [str(good)]
    assert str(bad) in document["skipped"]

    assert report(tmp_path, str(bad)) == EXIT_USAGE


def test_report_reads_report_md_for_a_merge_conflict_in_the_last_attempt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id = write_run(tmp_path, "conflicto", 0)
    store = FilesystemRunStore(tmp_path)
    store.write_report(run_id, "# QA Run\n\n- merge conflict integrating b-t1 into acme-be\n")

    assert report(tmp_path, str(run_id), "--json") == EXIT_OK

    document = json.loads(capsys.readouterr().out)
    assert document["verification"]["last_report_conflict"] is True


def test_report_of_an_unknown_or_malformed_run_is_a_usage_error(tmp_path: Path) -> None:
    write_run(tmp_path, "uno", 0)

    assert report(tmp_path, "20261127-021500-nope") == EXIT_USAGE
    assert report(tmp_path, "../etc") == EXIT_USAGE


def test_report_with_no_runs_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert report(tmp_path) == EXIT_OK
    assert "no runs yet" in capsys.readouterr().out

    assert report(tmp_path, "--all") == EXIT_OK
    assert "no runs" in capsys.readouterr().out


def test_a_run_id_and_all_or_last_are_exclusive(tmp_path: Path) -> None:
    run_id = write_run(tmp_path, "uno", 0)

    with pytest.raises(SystemExit) as exit_info:
        report(tmp_path, str(run_id), "--all")
    assert exit_info.value.code == 2
    with pytest.raises(SystemExit):
        report(tmp_path, "--last", "0")


def test_report_changes_nothing_on_disk(tmp_path: Path) -> None:
    write_run(tmp_path, "uno", 0, capped=True)
    runs = tmp_path / ".herdr" / "runs"

    def snapshot() -> dict[str, tuple[float, int]]:
        return {
            str(p.relative_to(runs)): (p.stat().st_mtime_ns, p.stat().st_size)
            for p in sorted(runs.rglob("*"))
        }

    before = snapshot()
    assert report(tmp_path, "--all") == EXIT_OK
    assert report(tmp_path) == EXIT_OK

    assert snapshot() == before
    assert not list(runs.rglob("orq.pid"))


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (None, "n/d"),
        (0, "0s"),
        (59.4, "59s"),
        (61, "1m 01s"),
        (3_600 + 5 * 60, "1h 05m"),
        (2 * 86_400 + 3 * 3_600 + 7 * 60, "2d 03h 07m"),
    ],
)
def test_durations_are_short_and_unknown_is_nd(seconds: float | None, text: str) -> None:
    assert fmt_duration(seconds) == text


def test_rates_show_counts_and_a_percentage_or_nd() -> None:
    assert fmt_rate(Rate(1, 4)) == "1/4 (25%)"
    assert fmt_rate(Rate(0, 0)) == "n/d"


def add_events(parent: Path, run_id: RunId, *entries: tuple[float, str, dict[str, str]]) -> None:
    """Merge ``entries`` (minutes after the run's start) into the journal, in time order."""
    store = FilesystemRunStore(parent)
    journal = store.events(run_id)
    start = datetime.fromisoformat(journal[0].at)
    for minutes, kind, detail in entries:
        journal.append(JournalEntry((start + timedelta(minutes=minutes)).isoformat(), kind, detail))
    lines = [json.dumps(e.to_document()) for e in sorted(journal, key=lambda e: e.at)]
    (store.run_dir(run_id) / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


ROUND = {"task": "t1", "round": "2", "from": "1", "state": "pr_open", "final": "yes"}
PLANNER = {"role": "planner", "backend": "claude", "input_tokens": "1200"}
CONFLICT = {"cause": "conflict", "repo": "acme-be", "branch": "origin/b-t1", "files": "a.ts"}
NEW_EVENTS: tuple[tuple[float, str, dict[str, str]], ...] = (
    (0.5, "agent_call", {**PLANNER, "output_tokens": "300", "cost_usd": "0.12"}),
    (0.9, "plan_attempts", {"attempts": "2", "backend": "claude", "repaired": "yes"}),
    (30, "task_round", ROUND),
    (65, "integration_failed", CONFLICT),  # inside the first verification attempt
    (95, "e2e_result", {"first_run": "failed", "repair": "passed", "final": "passed"}),
)


def test_report_shows_what_the_new_journal_events_say(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id = write_run(tmp_path, "nuevo", 0)
    add_events(tmp_path, run_id, *NEW_EVENTS)

    assert report(tmp_path, str(run_id)) == EXIT_OK

    out = capsys.readouterr().out
    assert "valid first time: no   attempts: 2" in out
    assert "rounds 2  " in out
    assert "integration failed: conflict  repo=acme-be branch=origin/b-t1 files=a.ts" in out
    assert "E2E: first run failed, repair passed, final passed" in out
    assert "agent usage: 1 call(s)  tokens in 1,200 / out 300  cost $0.1200" in out
    assert "planner" in out


def test_report_json_and_aggregate_carry_the_new_events(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id = write_run(tmp_path, "nuevo", 0)
    add_events(tmp_path, run_id, *NEW_EVENTS)

    assert report(tmp_path, "--all", "--json") == EXIT_OK

    document = json.loads(capsys.readouterr().out)
    [run] = document["runs"]
    assert run["planning"] == {"failures": 0, "attempts": 2, "repaired": True}
    assert run["tasks"][0]["rounds"] == 2
    assert run["usage"]["by_role"]["planner"]["cost_usd"] == 0.12
    assert document["aggregate"]["agents"]["cost_usd_total"] == 0.12
    assert document["aggregate"]["planning"]["repaired"]["count"] == 1


def test_report_task_rounds_and_caps_are_unchanged_by_the_shared_round_reader(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``failures`` reads rounds and caps with the same helper: pin what ``report`` prints."""
    from_text = write_run(tmp_path, "texto", 0, capped=True)
    from_events = write_run(tmp_path, "eventos", 600, capped=True)
    capped_round = {**ROUND, "round": "3", "state": "capped", "final": "no"}
    add_events(tmp_path, from_events, (21, "task_round", capped_round), (30, "task_round", ROUND))

    assert report(tmp_path, "--all", "--json") == EXIT_OK

    runs = json.loads(capsys.readouterr().out)["runs"]
    pinned = ("capped_count", "rounds_at_cap", "rounds", "rounds_source")
    tasks = {run["run_id"]: {k: run["tasks"][0][k] for k in pinned} for run in runs}
    assert tasks == {
        str(from_text): {
            "capped_count": 1,
            "rounds_at_cap": 2,
            "rounds": 2,
            "rounds_source": "cap_detail",
        },
        str(from_events): {
            "capped_count": 1,
            "rounds_at_cap": 3,
            "rounds": 2,
            "rounds_source": "task_round",
        },
    }
    assert report(tmp_path, str(from_events)) == EXIT_OK
    assert "capped x1 (round 3)  rounds 2  " in capsys.readouterr().out


def write_flow_log(root: Path) -> None:
    store = FilesystemFlowStore(root)
    flow = store.for_key("demo@feat")
    flow.record_event("owner", "arm", "ok")
    flow.record_event("flow", "round", "sent", 1)
    flow.record_event("flow", "round", "sent", 2)
    flow.record_event("flow", "cap", "capped", 2)
    flow.record_event("flow", "delivery", "asked", 2)
    (flow.root / "inbox").mkdir(parents=True)
    (flow.root / "inbox" / "review-1.md").write_text("PRIVATE finding text", encoding="utf-8")


def test_report_counts_flow_events_only_when_asked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_run(tmp_path, "uno", 0)
    write_flow_log(tmp_path / "flows")

    assert report(tmp_path, "--json") == EXIT_OK
    assert "flows" not in json.loads(capsys.readouterr().out)

    state = str(tmp_path / "flows")
    assert report(tmp_path, "--json", "--flows", "--flow-state-dir", state) == EXIT_OK
    document = json.loads(capsys.readouterr().out)
    assert document["flows"] == {
        "flows": 1,
        "events": 5,
        "rounds_sent": 2,
        "caps": 1,
        "deliveries_asked": 1,
        "deliveries_blocked": 0,
        "deliveries_accepted": 0,
        "owner_actions": 1,
        "stages": {},
        "input_tokens": None,
        "output_tokens": None,
        "outcomes": ANY,
    }


def test_report_text_shows_the_flow_counts_and_nothing_from_the_flow_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_run(tmp_path, "uno", 0)
    write_flow_log(tmp_path / "flows")

    assert (
        report(tmp_path, "--all", "--flows", "--flow-state-dir", str(tmp_path / "flows")) == EXIT_OK
    )

    out = capsys.readouterr().out
    assert "flows (1 with events, 5 events; counts only):" in out
    assert "correction rounds sent: 2   round caps: 1" in out
    assert "PRIVATE" not in out
    assert "demo@feat" not in out


def test_report_flows_without_any_flow_state_is_all_zeros(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_run(tmp_path, "uno", 0)

    assert (
        report(tmp_path, "--json", "--flows", "--flow-state-dir", str(tmp_path / "none")) == EXIT_OK
    )

    assert json.loads(capsys.readouterr().out)["flows"]["events"] == 0


def fake_titles(titles: list[str], seen: list[tuple[str | None, int, str | None]]) -> MergedTitles:
    def fetch(repo: str | None, limit: int, cwd: str | None) -> list[str]:
        seen.append((repo, limit, cwd))
        return titles

    return fetch


def report_args(**changes: object) -> argparse.Namespace:
    base = {
        "run_id": None,
        "all": True,
        "last": None,
        "json": True,
        "flows": False,
        "flow_state_dir": None,
        "with_reverts": False,
        "reverts_repo": None,
        "parent": ".",
    }
    return argparse.Namespace(**(base | changes))


def test_without_the_flag_gh_is_never_called_and_no_reverts_appear(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_run(tmp_path, "uno", 0)
    seen: list[tuple[str | None, int, str | None]] = []

    run_report(FilesystemRunStore(tmp_path), report_args(), merged_titles=fake_titles([], seen))

    assert seen == []
    assert "reverts" not in json.loads(capsys.readouterr().out)


def test_with_reverts_prints_the_rate_and_no_titles(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_run(tmp_path, "uno", 0)
    seen: list[tuple[str | None, int, str | None]] = []
    titles = ['Revert "feat: private thing"', "feat: private thing", "fix: a", "fix: b"]
    store = FilesystemRunStore(tmp_path)

    run_report(
        store,
        report_args(with_reverts=True, reverts_repo="acme/be", parent=str(tmp_path)),
        merged_titles=fake_titles(titles, seen),
    )

    out = capsys.readouterr().out
    assert seen == [("acme/be", 100, str(tmp_path))]
    assert json.loads(out)["reverts"] == {
        "window": 100,
        "reverted": 1,
        "merged": 3,
        "rate": 0.3333,
        "error": None,
    }
    assert "private" not in out

    run_report(
        store,
        report_args(with_reverts=True, json=False),
        merged_titles=fake_titles(titles, seen),
    )
    assert "revert rate: 1/3 (33%) of the newest 100 merged PRs" in capsys.readouterr().out


def test_a_gh_failure_prints_n_d_and_the_report_still_succeeds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_run(tmp_path, "uno", 0)

    def broken(_repo: str | None, _limit: int, _cwd: str | None) -> list[str]:
        raise GitHostError("gh pr list: not logged in\nsecond line")

    code = run_report(
        FilesystemRunStore(tmp_path),
        report_args(with_reverts=True, json=False),
        merged_titles=broken,
    )

    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "revert rate: n/d (gh pr list: not logged in)" in out
    assert "second line" not in out


def test_the_cli_accepts_the_flags_and_runs_nothing_else_without_them(tmp_path: Path) -> None:
    write_run(tmp_path, "uno", 0)

    assert report(tmp_path, "--all") == EXIT_OK
    with pytest.raises(SystemExit):
        report(tmp_path, "--reverts-repo")

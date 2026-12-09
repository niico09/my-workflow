"""``herdr-orq failures`` on run folders written the way herdr-orq writes them."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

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
from herdr_kit.adapters.fs_run_store import FilesystemRunStore
from herdr_kit.cli.exit_codes import EXIT_OK
from herdr_kit.cli.orq import OrqDependencies, main
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.orchestration.domain.run import RunId, RunState

if TYPE_CHECKING:
    from pathlib import Path

T0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
H1 = "builtin@1.0.0+aaaa1111"
H2 = "variant@2.0.0+bbbb2222"
SECRET = "ANTHROPIC_API_KEY=sk-abcdefghijklmnopqrstuvwx"  # noqa: S105 (a fake secret)


def deps() -> OrqDependencies:
    """Nothing here is used by ``failures``: it only reads the run journals."""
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
        verification=lambda _args: pytest.fail("failures must not verify anything"),
        holders=lambda _run_dir: FakeRunHolders(),
    )


def failures(parent: Path, *argv: str) -> int:
    return main(["failures", *argv, "--parent", str(parent)], deps())


def write_run(parent: Path, slug: str, start: int, *events: tuple[str, dict[str, str]]) -> RunId:
    store = FilesystemRunStore(parent)
    created = T0 + timedelta(minutes=start)
    run_id = RunId.new(created, slug)
    store.create(RunState.start(run_id, str(parent), f"{slug} {SECRET}", None, created))
    for offset, (kind, detail) in enumerate(events):
        at = (created + timedelta(seconds=offset)).isoformat()
        store.append_event(run_id, JournalEntry(at, kind, detail))
    return run_id


def call(harness: str) -> tuple[str, dict[str, str]]:
    return "agent_call", {"role": "planner", "backend": "claude", "harness": harness}


def write_runs(parent: Path) -> tuple[RunId, RunId, RunId]:
    capped = write_run(
        parent,
        "capped",
        0,
        call(H1),
        ("task_round", {"task": "t1", "round": "2", "state": "capped", "final": "yes"}),
        ("task_status", {"task": "t1", "from": "developing", "to": "capped"}),
        ("impossible", {"task": "t1", "path": "/x/IMPOSSIBLE/t1.md"}),
    )
    planning = write_run(parent, "planning", 1, call(H2), ("planning_failed", {"error": SECRET}))
    old = write_run(
        parent,
        "old",
        2,
        ("verification", {"verdict": "failed", "report": "/x/report.md"}),
    )
    return capped, planning, old


def test_failures_prints_one_section_per_harness_sorted_by_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capped, planning, old = write_runs(tmp_path)

    assert failures(tmp_path) == EXIT_OK

    out = capsys.readouterr().out
    assert out.index(f"harness {H1}") < out.index("harness unknown") < out.index(f"harness {H2}")
    assert f"{capped}  t1  first_review_failed  round 2" in out
    assert f"{capped}  t1  capped  /x/IMPOSSIBLE/t1.md" in out
    assert f"{planning}  -  planning_failed  1 event(s)" in out
    assert f"{old}  -  verification_failed  /x/report.md" in out
    assert "capped: 1/1 (100%)" in out
    assert "sk-" not in out
    assert "API_KEY" not in out


def test_failures_harness_filter_keeps_one_group_and_an_unknown_id_is_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_runs(tmp_path)

    assert failures(tmp_path, "--harness", H2) == EXIT_OK
    out = capsys.readouterr().out
    assert f"harness {H2}" in out
    assert H1 not in out

    assert failures(tmp_path, "--harness", "nope@0+0", "--json") == EXIT_OK
    document = json.loads(capsys.readouterr().out)
    assert document["harnesses"] == []
    assert document["harness_filter"] == "nope@0+0"


def test_failures_json_has_the_same_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capped, _, _ = write_runs(tmp_path)

    assert failures(tmp_path, "--json") == EXIT_OK

    document = json.loads(capsys.readouterr().out)
    assert [group["harness"] for group in document["harnesses"]] == [H1, "unknown", H2]
    first = document["harnesses"][0]
    assert first["runs"] == 1
    assert first["tasks"] == 1
    assert first["capped"] == {"count": 1, "of": 1, "rate": 1.0}
    assert first["first_review_failed"] == {"count": 1, "of": 1, "rate": 1.0}
    assert first["planning_failed"] == {"count": 0, "of": 1, "rate": 0.0}
    assert first["verification_failed"] == {"count": 0, "of": 0, "rate": None}
    assert {"run_id": str(capped), "task": "t1", "kind": "capped"}.items() <= first["failures"][
        1
    ].items()
    assert document["skipped"] == []
    assert "sk-" not in json.dumps(document)


def test_failures_with_no_runs_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert failures(tmp_path) == EXIT_OK

    assert "no runs" in capsys.readouterr().out


def test_an_unreadable_journal_is_skipped_without_its_content(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = write_run(tmp_path, "broken", 0, call(H1))
    store = FilesystemRunStore(tmp_path)
    (store.run_dir(broken) / "events.jsonl").write_text(f'{{"oops": "{SECRET}"}}\n')

    assert failures(tmp_path) == EXIT_OK

    out = capsys.readouterr().out
    assert f"{broken}  unreadable journal" in out
    assert "sk-" not in out


def test_failures_changes_nothing_on_disk(tmp_path: Path) -> None:
    write_runs(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    assert failures(tmp_path, "--json") == EXIT_OK

    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before

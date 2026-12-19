"""Opt-in deterministic pre-review checks gate both the watcher and manual review.

A required failure must never wake an LLM gate: the finding goes straight to the
developer inbox and the cycle drains it (or ``review`` exits with the gate code).
Without ``pre_review_checks`` the existing review flow is untouched.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import TYPE_CHECKING, Any, cast

from support.sandbox import PACKAGE_COMMAND, Sandbox, default_config

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli import _legacy_flow
from herdr_kit.cli._legacy_flow import candidate_hash
from herdr_kit.cli.exit_codes import EXIT_CAP, EXIT_GATE, EXIT_OK
from herdr_kit.flow.domain.checks_gate import PreReviewCheck
from herdr_kit.flow.domain.events import parse_log

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

DIFF = "ad82d5d8350d161e"
run_cycle = cast(
    "Callable[..., None]",
    _legacy_flow.run_cycle,  # pyright: ignore[reportUnknownMemberType]
)


def ignore(_text: str) -> None:
    return None


REPO: dict[str, Any] = {
    "name": "demo",
    "base": "demo",
    "max_rounds": 2,
    "gates": {"qa": "demo-qa", "review": "demo-review"},
}


def write_config(tmp_path: Path, checks: list[dict[str, Any]] | None) -> Path:
    entry: dict[str, Any] = {
        "worker": "demo-dev",
        "gates": {"qa": "demo-qa", "review": "demo-review"},
        "path": str(tmp_path),
    }
    if checks is not None:
        entry["pre_review_checks"] = checks
    config = {
        "defaults": {"max_rounds": 2, "timeout_ms": 900000},
        "repos": {"demo": entry},
    }
    path = tmp_path / "flow.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def failing_check() -> dict[str, Any]:
    return {
        "name": "lint",
        "cmd": [
            sys.executable,
            "-c",
            "print('E501 line too long'); raise SystemExit(1)",
        ],
    }


def same_diff(*_args: Any, **_kwargs: Any) -> str:
    """The tree did not move while the checks ran."""
    return DIFF


def test_run_cycle_bounces_required_precheck_without_waking_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_config(tmp_path, [failing_check()])
    work = tmp_path / "work"
    work.mkdir()
    state = FilesystemFlowState(tmp_path / "state", "demo")
    state.ensure()
    gate_calls: list[object] = []
    drains: list[argparse.Namespace] = []

    def fake_prompt_gates(*args: object, **kwargs: object) -> list[tuple[str, str]]:
        gate_calls.append((args, kwargs))
        return []

    def fake_drain(args: argparse.Namespace) -> int:
        drains.append(args)
        return EXIT_OK

    monkeypatch.setattr(_legacy_flow, "prompt_gates", fake_prompt_gates)
    monkeypatch.setattr(_legacy_flow, "cmd_drain", fake_drain)
    monkeypatch.setattr(_legacy_flow, "candidate_hash", same_diff)
    args = argparse.Namespace(
        config=str(config_path), state_dir=str(tmp_path / "state"), repo="demo"
    )

    run_cycle(
        args,
        REPO,
        state,
        list(REPO["gates"]),
        {},
        str(work),
        DIFF,
        ignore,
        ignore,
    )

    assert gate_calls == []
    assert len(drains) == 1
    assert state.processed_hash() == DIFF
    finding = state.inbox / f"precheck-{DIFF}.md"
    assert finding.exists()
    text = finding.read_text(encoding="utf-8")
    assert "lint (required) - exit code 1" in text
    assert "E501 line too long" in text
    events = [
        (event.action, event.result)
        for event in parse_log((state.root / "events.jsonl").read_text(encoding="utf-8"))
    ]
    assert ("precheck", "fail") in events
    assert not any(action == "gate" for action, _ in events)


def test_run_cycle_precheck_cap_is_handled_like_a_failing_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_config(tmp_path, [failing_check()])
    work = tmp_path / "work"
    work.mkdir()
    state = FilesystemFlowState(tmp_path / "state", "demo")
    state.ensure()
    logs: list[str] = []

    def fake_prompt_gates(*_args: Any, **_kwargs: Any) -> list[tuple[str, str]]:
        return []

    def fake_drain(_args: argparse.Namespace) -> int:
        return EXIT_CAP

    monkeypatch.setattr(_legacy_flow, "prompt_gates", fake_prompt_gates)
    monkeypatch.setattr(_legacy_flow, "cmd_drain", fake_drain)
    monkeypatch.setattr(_legacy_flow, "candidate_hash", same_diff)
    args = argparse.Namespace(
        config=str(config_path), state_dir=str(tmp_path / "state"), repo="demo"
    )

    run_cycle(
        args,
        REPO,
        state,
        list(REPO["gates"]),
        {},
        str(work),
        DIFF,
        logs.append,
        ignore,
    )

    assert any("tope de rondas" in line for line in logs)
    assert state.processed_hash() == DIFF


def test_run_cycle_without_pre_review_checks_still_prompts_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_config(tmp_path, None)
    state = FilesystemFlowState(tmp_path / "state", "demo")
    state.ensure()
    state.verdict_dir.mkdir(parents=True, exist_ok=True)
    for role in ("qa", "review"):
        (state.verdict_dir / f"{role}.{DIFF}").write_text("fail\n", encoding="utf-8")
    (state.inbox / "qa-finding.md").write_text("finding\n", encoding="utf-8")
    prompted: list[list[str]] = []

    def fake_prompt_gates(
        _repo: dict[str, Any],
        briefs: list[tuple[str, str]],
        *_args: object,
        **_kwargs: object,
    ) -> list[tuple[str, str]]:
        prompted.append([role for role, _brief in briefs])
        return []

    def fake_build_brief(*_args: Any, **_kwargs: Any) -> str:
        return "brief"

    def fake_agent_status(_name: str) -> str:
        return "idle"

    def fake_candidate_hash(*_args: Any, **_kwargs: Any) -> str:
        return DIFF

    def fake_drain(_args: argparse.Namespace) -> int:
        return EXIT_OK

    monkeypatch.setattr(_legacy_flow, "build_brief", fake_build_brief)
    monkeypatch.setattr(_legacy_flow, "prompt_gates", fake_prompt_gates)
    monkeypatch.setattr(_legacy_flow, "_agent_status", fake_agent_status)
    monkeypatch.setattr(_legacy_flow, "candidate_hash", fake_candidate_hash)
    monkeypatch.setattr(_legacy_flow, "cmd_drain", fake_drain)
    args = argparse.Namespace(
        config=str(config_path), state_dir=str(tmp_path / "state"), repo="demo"
    )

    run_cycle(
        args,
        REPO,
        state,
        list(REPO["gates"]),
        {},
        str(tmp_path),
        DIFF,
        ignore,
        ignore,
    )

    assert prompted == [["qa", "review"]]
    assert (state.inbox / "qa-finding.md").exists()
    assert not list(state.inbox.glob("precheck-*.md"))
    events = parse_log((state.root / "events.jsonl").read_text(encoding="utf-8"))
    assert not any(event.action == "precheck" for event in events)


def sandbox_with_checks(tmp_path: Path, checks: list[dict[str, Any]]) -> Sandbox:
    box = Sandbox(tmp_path, PACKAGE_COMMAND)
    config = default_config(box.checkout)
    config["repos"]["demo"]["pre_review_checks"] = checks
    box.write_config(config)
    return box


def prepare_flow(box: Sandbox) -> tuple[Path, Path, str]:
    repo = box.git_repo()
    flow_dir = box.flow_dir("demo")
    flow_dir.mkdir(parents=True)
    (flow_dir / "cwd").write_text(f"{repo}\n", encoding="utf-8")
    return repo, flow_dir, candidate_hash(str(repo))


def test_cmd_review_failure_exits_gate_and_never_prompts_gates(tmp_path: Path) -> None:
    box = sandbox_with_checks(tmp_path, [failing_check()])
    _repo, flow_dir, diff_hash = prepare_flow(box)

    proc = box.run("review", "demo")

    assert proc.returncode == EXIT_GATE
    assert "precheck failed" in proc.stderr
    assert box.calls("herdr") == []
    finding = flow_dir / "inbox" / f"precheck-{diff_hash}.md"
    assert finding.exists()
    assert "E501 line too long" in finding.read_text(encoding="utf-8")
    events = parse_log((flow_dir / "events.jsonl").read_text(encoding="utf-8"))
    assert any(event.action == "precheck" and event.result == "fail" for event in events)


def test_precheck_command_passes_and_fails_with_gate_exit(tmp_path: Path) -> None:
    box = sandbox_with_checks(
        tmp_path,
        [
            {
                "name": "ok-check",
                "cmd": [sys.executable, "-c", "print('fine')"],
            }
        ],
    )
    _repo, _flow_dir, _diff_hash = prepare_flow(box)

    good = box.run("precheck", "demo")
    assert (good.returncode, "ok-check: ok" in good.stdout) == (EXIT_OK, True)

    box = sandbox_with_checks(tmp_path / "failing", [failing_check()])
    prepare_flow(box)
    bad = box.run("precheck", "demo")
    assert bad.returncode == EXIT_GATE
    assert "lint: fail" in bad.stdout


def test_precheck_command_without_checks_exits_zero(tmp_path: Path) -> None:
    box = Sandbox(tmp_path, PACKAGE_COMMAND)

    proc = box.run("precheck", "demo")

    assert proc.returncode == EXIT_OK
    assert "no pre_review_checks configured" in proc.stdout


def test_precheck_dry_run_lists_checks_without_running_them(tmp_path: Path) -> None:
    marker = tmp_path / "should-not-exist"
    box = sandbox_with_checks(
        tmp_path,
        [
            {
                "name": "writes-marker",
                "cmd": [
                    sys.executable,
                    "-c",
                    f"open({str(marker)!r}, 'w').write('ran')",
                ],
            }
        ],
    )
    prepare_flow(box)

    proc = box.run("precheck", "demo", "--dry-run")

    assert proc.returncode == EXIT_OK
    assert "writes-marker" in proc.stdout
    assert not marker.exists()


def test_a_timed_out_check_takes_its_child_processes_down_with_it(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    grandchild = (
        "import os, pathlib, time; "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); time.sleep(30)"
    )
    script = (
        "import pathlib, subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', {grandchild!r}])\n"
        f"while not pathlib.Path({str(pid_file)!r}).exists(): time.sleep(0.05)\n"
        "print('started', flush=True)\n"
        "time.sleep(30)\n"
    )
    check = PreReviewCheck(name="e2e", cmd=(sys.executable, "-c", script), timeout_s=2.0)
    started = time.monotonic()

    (result,) = _legacy_flow.run_pre_review_checks((check,), str(tmp_path))

    assert time.monotonic() - started < 10
    assert result.timed_out
    assert result.exit_code is None
    assert "started" in result.output
    assert not _alive(int(pid_file.read_text(encoding="utf-8")))


def _alive(pid: int) -> bool:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        time.sleep(0.05)
    return True


def test_run_cycle_drops_a_precheck_failure_when_the_diff_changed_during_the_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_config(tmp_path, [failing_check()])
    work = tmp_path / "work"
    work.mkdir()
    state = FilesystemFlowState(tmp_path / "state", "demo")
    state.ensure()
    gate_calls: list[object] = []
    drains: list[argparse.Namespace] = []
    logs: list[str] = []

    def fake_prompt_gates(*args: object, **kwargs: object) -> list[tuple[str, str]]:
        gate_calls.append((args, kwargs))
        return []

    def fake_drain(args: argparse.Namespace) -> int:
        drains.append(args)
        return EXIT_OK

    def edited_meanwhile(*_args: Any, **_kwargs: Any) -> str:
        return "0123456789abcdef"

    monkeypatch.setattr(_legacy_flow, "prompt_gates", fake_prompt_gates)
    monkeypatch.setattr(_legacy_flow, "cmd_drain", fake_drain)
    monkeypatch.setattr(_legacy_flow, "candidate_hash", edited_meanwhile)
    args = argparse.Namespace(
        config=str(config_path), state_dir=str(tmp_path / "state"), repo="demo"
    )

    run_cycle(args, REPO, state, list(REPO["gates"]), {}, str(work), DIFF, logs.append, ignore)

    assert gate_calls == []
    assert drains == []
    assert state.processed_hash() != DIFF
    assert not (state.inbox / f"precheck-{DIFF}.md").exists()
    assert any("el diff cambió durante el precheck" in line for line in logs)

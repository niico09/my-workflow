"""``events.jsonl``: each flow records who asked, what ran and the result, never any text.

Packaged CLI only (the legacy snapshot has no event log).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from support.sandbox import PACKAGE_COMMAND, Sandbox

from herdr_kit.cli.exit_codes import EXIT_CAP, EXIT_OK
from herdr_kit.flow.domain.events import parse_log

if TYPE_CHECKING:
    from pathlib import Path

DIFF = "ad82d5d8350d161e"
LEAKY = "API_TOKEN=abc123def456"


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path, PACKAGE_COMMAND)


def raw(flow: Path) -> str:
    return (flow / "events.jsonl").read_text(encoding="utf-8")


def pairs(flow: Path) -> list[tuple[str, str, str]]:
    return [(e.actor, e.action, e.result) for e in parse_log(raw(flow))]


def test_a_finding_and_a_verdict_are_recorded_by_role(sandbox: Sandbox) -> None:
    flow = sandbox.flow_dir("demo")

    assert sandbox.run("post", "demo", "review", "-m", f"fix {LEAKY}").returncode == EXIT_OK
    assert sandbox.run("verdict", "demo", "qa", DIFF, "--fail").returncode == EXIT_OK

    assert pairs(flow) == [("review", "post", "ok"), ("qa", "verdict", "fail")]


def test_the_log_never_holds_the_finding_text_a_diff_or_a_secret(sandbox: Sandbox) -> None:
    flow = sandbox.flow_dir("demo")

    sandbox.run("post", "demo", "review", "-m", f"rotate {LEAKY} in config.ts")
    sandbox.run("verdict", "demo", "review", DIFF, "--pass")

    text = raw(flow)
    assert "abc123def456" not in text
    assert "API_TOKEN" not in text
    assert "rotate" not in text
    assert "config.ts" not in text
    assert DIFF not in text
    for line in text.splitlines():
        assert set(json.loads(line)) <= {"at", "actor", "action", "result", "round"}


def test_the_cap_and_a_reset_are_recorded(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["notification"], rc=0)
    flow = sandbox.flow_dir("demo")
    (flow / "inbox").mkdir(parents=True)
    (flow / "inbox" / "review-20261203T013000-0001.md").write_text("x\n", encoding="utf-8")
    (flow / "round").write_text("2\n", encoding="utf-8")

    assert sandbox.run("drain", "demo").returncode == EXIT_CAP
    assert sandbox.run("reset", "demo").returncode == EXIT_OK

    assert pairs(flow) == [("flow", "cap", "capped"), ("owner", "reset", "ok")]
    assert parse_log(raw(flow))[0].round == 2


def test_a_log_that_cannot_be_written_does_not_break_the_command(sandbox: Sandbox) -> None:
    flow = sandbox.flow_dir("demo")
    flow.mkdir(parents=True)
    (flow / "events.jsonl").mkdir()

    assert sandbox.run("verdict", "demo", "qa", DIFF, "--pass").returncode == EXIT_OK
    assert (flow / "verdicts" / f"qa.{DIFF}").read_text(encoding="utf-8").strip() == "pass"

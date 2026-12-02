"""``herdr-flow wait`` (packaged CLI only): exit codes and the --json contract."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from support.sandbox import PACKAGE_COMMAND, Sandbox

if TYPE_CHECKING:
    from pathlib import Path

PR = "https://example.invalid/pr/9"


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path, PACKAGE_COMMAND)


def put(sandbox: Sandbox, key: str, name: str, text: str) -> None:
    path = sandbox.flow_dir(key) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_pr_reached_prints_one_json_object_and_exits_0(sandbox: Sandbox) -> None:
    put(sandbox, "demo@feat", "pr_url", PR + "\n")
    put(sandbox, "demo@feat", "round", "1\n")

    proc = sandbox.run("wait", "demo@feat", "--until", "pr", "--json")

    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert proc.stdout.count("\n") == 1
    assert {k: v for k, v in result.items() if k != "elapsed_s"} == {
        "key": "demo@feat",
        "until": "pr",
        "state": "reached",
        "pr_url": PR,
        "round": 1,
    }
    assert isinstance(result["elapsed_s"], float)
    assert sandbox.calls() == []


def test_approved_reached(sandbox: Sandbox) -> None:
    put(sandbox, "demo", "processed_hash", "0123456789abcdef\n")
    put(sandbox, "demo", "verdicts/qa.0123456789abcdef", "pass\n")
    put(sandbox, "demo", "verdicts/review.0123456789abcdef", "pass\n")

    proc = sandbox.run("wait", "demo", "--until", "approved", "--json")

    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["state"] == "reached"
    assert "pr_url" not in json.loads(proc.stdout)


def test_capped_while_waiting_for_a_pr_exits_3(sandbox: Sandbox) -> None:
    put(sandbox, "demo", "round", "2\n")
    put(sandbox, "demo", "reviewed_round", "2\n")
    put(sandbox, "demo", "inbox/qa-1.md", "finding\n")

    proc = sandbox.run("wait", "demo", "--until", "pr", "--json")

    assert proc.returncode == 3
    assert json.loads(proc.stdout)["state"] == "capped"


def test_capped_as_the_target_exits_0(sandbox: Sandbox) -> None:
    put(sandbox, "demo", "round", "2\n")
    put(sandbox, "demo", "reviewed_round", "2\n")
    put(sandbox, "demo", "inbox/qa-1.md", "finding\n")

    proc = sandbox.run("wait", "demo", "--until", "capped")

    assert proc.returncode == 0
    assert proc.stdout == "demo: reached (until capped), round 2/2\n"


def test_a_drain_in_flight_to_the_final_round_is_not_capped(sandbox: Sandbox) -> None:
    """The acme-be incident: round 2/2 sent, its review not done yet, 6 findings in the inbox."""
    key = "demo@acme-01"
    put(sandbox, key, "round", "2\n")
    put(sandbox, key, "reviewed_round", "1\n")
    put(sandbox, key, "processed_hash", "1422548ebab9c7d7\n")
    put(sandbox, key, "verdicts/qa.1422548ebab9c7d7", "fail\n")
    put(sandbox, key, "verdicts/review.1422548ebab9c7d7", "fail\n")
    for index in range(6):
        put(sandbox, key, f"inbox/review-{index}.md", "finding\n")

    proc = sandbox.run("wait", key, "--until", "pr", "--timeout", "0", "--json")

    assert proc.returncode == 7, proc.stdout
    assert json.loads(proc.stdout)["state"] == "timeout"

    # The final round passed and the developer delivered: the same poll now sees the PR.
    put(sandbox, key, "reviewed_round", "2\n")
    put(sandbox, key, "processed_hash", "ad82d5d8350d161e\n")
    put(sandbox, key, "pr_url", PR + "\n")
    for path in (sandbox.flow_dir(key) / "inbox").iterdir():
        path.unlink()

    proc = sandbox.run("wait", key, "--until", "pr", "--timeout", "0", "--json")

    assert proc.returncode == 0, proc.stdout
    assert json.loads(proc.stdout)["pr_url"] == PR


def test_timeout_exits_7(sandbox: Sandbox) -> None:
    proc = sandbox.run("wait", "demo", "--until", "pr", "--timeout", "0", "--json")

    assert proc.returncode == 7
    result = json.loads(proc.stdout)
    assert (result["state"], result["round"]) == ("timeout", 0)


def test_a_short_timeout_really_polls(sandbox: Sandbox) -> None:
    proc = sandbox.run("wait", "demo", "--until", "approved", "--timeout", "0.2", "--poll", "0.05")

    assert proc.returncode == 7
    assert proc.stdout.startswith("demo: timeout (until approved), round 0/2")


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["nope", "--until", "pr"], "unknown repo 'nope'"),
        (["demo", "--until", "pr", "--poll", "0"], "--poll must be > 0"),
        (["demo", "--until", "pr", "--timeout", "-1"], "--timeout must be >= 0"),
    ],
)
def test_usage_and_config_errors_exit_1(sandbox: Sandbox, args: list[str], message: str) -> None:
    proc = sandbox.run("wait", *args)

    assert proc.returncode == 1
    assert message in proc.stderr


def test_until_is_required_and_closed(sandbox: Sandbox) -> None:
    proc = sandbox.run("wait", "demo", "--until", "merged")

    assert proc.returncode == 2
    assert "invalid choice: 'merged'" in proc.stderr

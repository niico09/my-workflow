"""post / status / drain / reset / purge: their effects on the per-flow state directory."""

from __future__ import annotations

import re
from datetime import datetime, tzinfo
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path
    from types import ModuleType

    import pytest
    from conftest import Sandbox

FINDING_NAME = re.compile(r"^(?P<role>[a-z]+)-\d{8}T\d{6}-(?P<seq>\d{4})\.md$")


def inbox(sandbox: Sandbox, key: str = "demo") -> list[Path]:
    return sorted((sandbox.flow_dir(key) / "inbox").glob("*.md"))


def post(sandbox: Sandbox, body: str, key: str = "demo", role: str = "qa") -> None:
    proc = sandbox.run("post", key, role, "-m", body)
    assert proc.returncode == 0, proc.stderr


# --------------------------------------------------------------------------- post


def test_post_from_stdin_writes_one_inbox_file_with_header(sandbox: Sandbox) -> None:
    proc = sandbox.run("post", "demo", "qa", stdin="  N+1 in OrderService.list()  \n")

    assert proc.returncode == 0
    [path] = inbox(sandbox)
    assert proc.stdout == f"{path}\n"
    match = FINDING_NAME.match(path.name)
    assert match
    assert (match["role"], match["seq"]) == ("qa", "0001")
    assert path.read_text() == "<!-- herdr-flow role=qa diff=- -->\nN+1 in OrderService.list()\n"


def test_post_within_one_second_takes_the_next_free_sequence(
    inprocess: Sandbox, legacy: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> FrozenClock:
            return cls(2026, 1, 2, 3, 4, 5, tzinfo=tz)

    monkeypatch.setattr(legacy, "datetime", FrozenClock)
    base = ["--config", str(inprocess.config_path), "--state-dir", str(inprocess.state_dir)]
    taken = inprocess.flow_dir("demo") / "inbox" / "qa-20260102T030405-0002.md"
    taken.parent.mkdir(parents=True)
    taken.write_text("x")

    assert legacy.main([*base, "post", "demo", "qa", "-m", "a"]) == 0
    assert legacy.main([*base, "post", "demo", "qa", "-m", "b"]) == 0

    assert [p.name for p in inbox(inprocess)] == [
        "qa-20260102T030405-0001.md",
        "qa-20260102T030405-0002.md",
        "qa-20260102T030405-0003.md",
    ]


def test_post_message_flag_and_diff_without_pr_stays_in_inbox(sandbox: Sandbox) -> None:
    proc = sandbox.run("post", "demo", "review", "-m", "blocker x.py:3", "--diff", "abc")

    assert proc.returncode == 0
    [path] = inbox(sandbox)
    assert path.read_text().startswith("<!-- herdr-flow role=review diff=abc -->\n")
    assert proc.stdout.splitlines()[1] == "1 hallazgo(s) tardío(s) sin PR: quedan en la bandeja"
    assert sandbox.calls() == []


def test_post_refuses_empty_body(sandbox: Sandbox) -> None:
    proc = sandbox.run("post", "demo", "qa", stdin="   \n")

    assert proc.returncode == 1
    assert proc.stderr == "herdr-flow: empty finding refused (nothing written)\n"
    assert not sandbox.flow_dir("demo").exists()


def test_post_refuses_unknown_repo_without_creating_an_inbox(sandbox: Sandbox) -> None:
    proc = sandbox.run("post", "demi@x", "qa", "-m", "x")

    assert proc.returncode == 1
    assert "unknown repo 'demi' in flow key 'demi@x' (config has: demo)" in proc.stderr
    assert not sandbox.state_dir.exists()


def test_post_refuses_invalid_role(sandbox: Sandbox) -> None:
    proc = sandbox.run("post", "demo", "QA", "-m", "x")

    assert proc.returncode == 1
    assert "role must match" in proc.stderr


def test_post_defaults_to_xdg_state_home(sandbox: Sandbox) -> None:
    proc = sandbox.run(
        "--config",
        str(sandbox.config_path),
        "post",
        "demo#2",
        "qa",
        "-m",
        "x",
        global_opts=False,
    )

    assert proc.returncode == 0
    assert proc.stdout.startswith(
        str(sandbox.root / "state" / "herdr" / "flow" / "demo#2" / "inbox")
    )


# --------------------------------------------------------------------------- status


def test_status_lists_configured_and_on_disk_flows(sandbox: Sandbox) -> None:
    post(sandbox, "a")
    post(sandbox, "b", key="demo@feat/x")
    [demo_file] = inbox(sandbox)

    proc = sandbox.run("status")

    assert proc.returncode == 0
    lines = proc.stdout.splitlines()
    assert lines[0] == f"{'repo':<24} {'pendientes':>10}  ronda"
    assert lines[1] == f"{'demo':<24} {1:>10}  0/2"
    assert lines[2] == f"  - {demo_file.name}"
    assert lines[3] == f"{'demo@feat':<24} {0:>10}  0/2"  # the key's "/" made a nested dir
    assert lines[-1] == "total pendientes: 1"


def test_status_reports_resolution_errors_per_row(sandbox: Sandbox) -> None:
    (sandbox.state_dir / "ghost").mkdir(parents=True)

    proc = sandbox.run("status")

    assert proc.returncode == 0
    assert "ghost" in proc.stdout
    assert "unknown repo 'ghost'" in proc.stdout


# --------------------------------------------------------------------------- drain


def test_drain_with_empty_inbox(sandbox: Sandbox) -> None:
    proc = sandbox.run("drain", "demo")

    assert (proc.returncode, proc.stdout) == (0, "demo: nada pendiente\n")
    assert sandbox.calls() == []


def test_drain_dry_run_prints_prompt_and_keeps_round(sandbox: Sandbox) -> None:
    post(sandbox, "fix it")

    proc = sandbox.run("drain", "demo", "--dry-run")

    assert proc.returncode == 0
    assert proc.stdout.startswith("[Herdr flow] repo=demo ronda=1/2\n")
    assert "fix it" in proc.stdout
    assert proc.stdout.endswith("[dry run] no se envió nada; la ronda sigue en 0/2\n")
    assert not (sandbox.flow_dir("demo") / "round").exists()
    assert len(inbox(sandbox)) == 1
    assert sandbox.calls() == []


def test_drain_sends_one_prompt_counts_the_round_and_archives(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "prompt"], rc=0)
    post(sandbox, "fix it")
    [finding] = inbox(sandbox)

    proc = sandbox.run("drain", "demo")

    assert proc.returncode == 0
    state = sandbox.flow_dir("demo")
    assert (state / "round").read_text() == "1\n"
    assert inbox(sandbox) == []
    assert (state / "archive" / "r1" / finding.name).exists()
    [call] = sandbox.calls("herdr")
    assert call[:3] == ["agent", "prompt", "demo-dev"]
    assert call[3].startswith("[Herdr flow] repo=demo ronda=1/2\n")
    assert call[4:] == ["--wait", "--timeout", "900000"]
    assert proc.stdout.startswith("demo: ronda 1/2 enviada a demo-dev (1 hallazgo(s) archivados")


def test_drain_uses_suffixed_worker_for_a_branch_flow(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "prompt"], rc=0)
    post(sandbox, "fix", key="demo#2")

    assert sandbox.run("drain", "demo#2").returncode == 0
    assert sandbox.calls("herdr")[0][2] == "demo-dev-2"


def test_drain_herdr_failure_reverts_round_and_keeps_findings(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["agent", "prompt"], rc=1, stderr="agent_not_found")
    post(sandbox, "fix it")

    proc = sandbox.run("drain", "demo")

    assert proc.returncode == 5
    assert (sandbox.flow_dir("demo") / "round").read_text() == "0\n"
    assert len(inbox(sandbox)) == 1
    assert "herdr agent prompt failed: agent_not_found" in proc.stderr


def test_drain_at_round_cap_notifies_the_human_and_never_prompts(sandbox: Sandbox) -> None:
    sandbox.respond("herdr", ["notification"], rc=0)
    post(sandbox, "fix it")
    (sandbox.flow_dir("demo") / "round").write_text("2\n")

    proc = sandbox.run("drain", "demo")

    assert proc.returncode == 3
    assert "tope de rondas (2/2)" in proc.stdout
    [call] = sandbox.calls("herdr")
    assert call[:3] == ["notification", "show", "herdr-flow: demo en el tope de rondas"]
    assert call[-2:] == ["--sound", "request"]
    assert len(inbox(sandbox)) == 1


# --------------------------------------------------------------------------- reset


def test_reset_archives_inbox_and_zeroes_round_markers(sandbox: Sandbox) -> None:
    post(sandbox, "a")
    state = sandbox.flow_dir("demo")
    (state / "round").write_text("2\n")
    (state / "reviewed_round").write_text("1\n")

    proc = sandbox.run("reset", "demo")

    assert proc.returncode == 0
    assert re.fullmatch(
        r"demo: ronda 0/2, 1 hallazgo\(s\) archivados en .*/archive/reset-\d{8}T\d{6}\n",
        proc.stdout,
    )
    assert (state / "round").read_text() == "0\n"
    assert (state / "reviewed_round").read_text() == "-1\n"
    assert inbox(sandbox) == []
    assert len(list((state / "archive").glob("reset-*/*.md"))) == 1


def test_reset_with_empty_inbox(sandbox: Sandbox) -> None:
    proc = sandbox.run("reset", "demo")

    assert (proc.returncode, proc.stdout) == (0, "demo: ronda 0/2\n")


# --------------------------------------------------------------------------- purge


def test_purge_without_yes_lists_and_refuses(sandbox: Sandbox) -> None:
    post(sandbox, "a")

    proc = sandbox.run("purge", "demo")

    assert proc.returncode == 1
    assert proc.stdout.startswith("demo: 1 pendiente(s)\n")
    assert proc.stdout.endswith("total: 1 hallazgo(s)\n")
    assert proc.stderr == "borrado permanente: repetí con --yes\n"
    assert len(inbox(sandbox)) == 1


def test_purge_dry_run_deletes_nothing(sandbox: Sandbox) -> None:
    post(sandbox, "a")

    proc = sandbox.run("purge", "demo", "--dry-run", "--yes")

    assert proc.returncode == 0
    assert len(inbox(sandbox)) == 1


def test_purge_yes_deletes_without_archive(sandbox: Sandbox) -> None:
    post(sandbox, "a")
    post(sandbox, "b", key="demo#2")

    proc = sandbox.run("purge", "--all", "--yes")

    assert proc.returncode == 0
    assert inbox(sandbox) == []
    assert inbox(sandbox, "demo#2") == []
    assert not (sandbox.flow_dir("demo") / "archive").exists()
    assert proc.stdout.splitlines()[-1] == "total: 2 hallazgo(s) borrados"


def test_purge_nothing_pending(sandbox: Sandbox) -> None:
    assert sandbox.run("purge", "demo", "--yes").stdout == "demo: nada pendiente\n"
    assert sandbox.run("purge", "--all", "--yes").stdout == "nada pendiente\n"


def test_purge_argument_errors(sandbox: Sandbox) -> None:
    both = sandbox.run("purge", "demo", "--all")
    neither = sandbox.run("purge")
    typo = sandbox.run("purge", "demi", "--yes")

    assert (both.returncode, neither.returncode, typo.returncode) == (1, 1, 1)
    assert "pasá un flow key o --all, no los dos" in both.stderr
    assert "falta el flow key o --all" in neither.stderr
    assert "unknown repo 'demi'" in typo.stderr

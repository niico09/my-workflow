"""BwrapSandbox: the E2E agent runs inside bubblewrap, with only its worktree writable,
and never outside it (fail closed)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from support.agent_fakes import FakeCommandRunner, answering

from herdr_kit.adapters.bwrap_sandbox import (
    PI_STATE,
    BwrapSandbox,
    SandboxedRunner,
    SandboxError,
    SandboxLayout,
    detect_layout,
)
from herdr_kit.adapters.pi_cli_runner import PiCliRunner
from herdr_kit.adapters.process import ProcessResult
from herdr_kit.shared.ports.agent_runner import (
    AgentRequest,
    AgentSandboxUnavailable,
    AgentUnavailable,
    ToolPolicy,
)

HOME = "/home/dev"
LAYOUT = SandboxLayout(
    home=HOME,
    system=("/usr", "/etc"),
    optional_system=("/run/systemd/resolve",),
    symlinks=(("usr/bin", "/bin"), ("usr/lib", "/lib")),
    readonly=(f"{HOME}/.pi/agent/bin", f"{HOME}/.pi/agent/auth.json"),
    path=f"{HOME}/.pi/agent/bin:/usr/bin",
)
PI_ANSWER = (
    '{"type":"message_end","message":{"role":"assistant","content":'
    '[{"type":"text","text":"wrote it"}],"stopReason":"stop"}}\n'
)


def sandbox(
    tmp_path: Path,
    runner: FakeCommandRunner | None = None,
    *,
    host_env: bool = False,
    writable: tuple[str, ...] = (),
) -> tuple[BwrapSandbox, FakeCommandRunner, Path]:
    bwrap = tmp_path / "bwrap"
    bwrap.write_text("#!/bin/sh\n", encoding="utf-8")
    bwrap.chmod(0o755)
    worktree = tmp_path / "run" / "integ" / "acme-fe"
    worktree.mkdir(parents=True)
    runner = runner or answering(PI_ANSWER)
    environ = None if host_env else {}
    box = BwrapSandbox(lambda: LAYOUT, runner, bwrap=str(bwrap), environ=environ, writable=writable)
    return box, runner, worktree


def test_the_argv_isolates_everything_but_the_worktree(tmp_path: Path) -> None:
    box, _, worktree = sandbox(tmp_path)
    wt = str(worktree)

    argv = box.argv(wt, ["pi", "-p", "--", "hello"])

    assert argv == [
        str(tmp_path / "bwrap"),
        "--die-with-parent",
        "--unshare-all",
        "--share-net",
        "--unshare-user",
        "--disable-userns",
        "--new-session",
        "--clearenv",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/etc", "/etc",
        "--ro-bind-try", "/run/systemd/resolve", "/run/systemd/resolve",
        "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",  # noqa: S108
        "--tmpfs", HOME,
        "--ro-bind", f"{HOME}/.pi/agent/bin", f"{HOME}/.pi/agent/bin",
        "--ro-bind", f"{HOME}/.pi/agent/auth.json", f"{HOME}/.pi/agent/auth.json",
        "--bind", wt, wt,
        "--chdir", wt,
        "--setenv", "HOME", HOME,
        "--setenv", "PATH", f"{HOME}/.pi/agent/bin:/usr/bin",
        "--setenv", "TMPDIR", "/tmp",  # noqa: S108
        "--setenv", "PI_OFFLINE", "1",
        "--",
        "pi", "-p", "--", "hello",
    ]  # fmt: skip


def test_whitelisted_variables_pass_through_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LANG", "es_AR.UTF-8")
    monkeypatch.setenv("GH_TOKEN", "ghp_should_never_enter")
    box, _, worktree = sandbox(tmp_path, host_env=True)

    argv = box.argv(str(worktree), ["true"])

    at = argv.index("LANG")
    assert argv[at - 1 : at + 2] == ["--setenv", "LANG", "es_AR.UTF-8"]
    assert "ghp_should_never_enter" not in argv
    assert "GH_TOKEN" not in argv


def test_the_pi_runner_runs_wrapped_in_bwrap(tmp_path: Path) -> None:
    box, runner, worktree = sandbox(tmp_path)
    agent = SandboxedRunner(PiCliRunner(box, timeout_s=60.0), box)

    result = agent.run(AgentRequest("write the test", str(worktree), tools=ToolPolicy.FULL))

    assert result.text == "wrote it"
    [call] = runner.calls
    assert call.argv[0] == str(tmp_path / "bwrap")
    assert call.argv[call.argv.index("--") + 1 :][:2] == ["pi", "-p"]
    assert call.argv[-1] == "write the test"
    assert call.cwd == str(worktree)
    assert call.timeout_s == 60.0
    assert agent.backend == "pi"
    assert agent.supports_path_denies is False


def test_a_missing_bwrap_never_runs_the_agent(tmp_path: Path) -> None:
    runner = answering(PI_ANSWER)
    worktree = tmp_path / "wt"
    worktree.mkdir()
    box = BwrapSandbox(lambda: LAYOUT, runner, bwrap=str(tmp_path / "no-bwrap"))
    agent = SandboxedRunner(PiCliRunner(box), box)

    with pytest.raises(AgentSandboxUnavailable, match="bwrap") as caught:
        agent.run(AgentRequest("x", str(worktree), tools=ToolPolicy.FULL))

    assert isinstance(caught.value, AgentUnavailable)
    assert "did not run" in str(caught.value)
    assert runner.calls == []


def test_a_sandbox_that_cannot_start_is_an_error_not_a_fallback(tmp_path: Path) -> None:
    failing = FakeCommandRunner(ProcessResult(1, "", "bwrap: Can't mount proc on /newroot/proc"))
    box, runner, worktree = sandbox(tmp_path, failing)
    agent = SandboxedRunner(PiCliRunner(box), box)

    with pytest.raises(AgentSandboxUnavailable, match="Can't mount proc"):
        agent.run(AgentRequest("x", str(worktree), tools=ToolPolicy.FULL))

    assert len(runner.calls) == 1  # only the sandboxed attempt, no unsandboxed retry


def test_a_layout_that_cannot_be_detected_never_runs_the_agent(tmp_path: Path) -> None:
    def broken() -> SandboxLayout:
        raise SandboxError("pi is not on PATH")

    box, runner, worktree = sandbox(tmp_path)
    box = BwrapSandbox(broken, runner, bwrap=str(tmp_path / "bwrap"))

    with pytest.raises(AgentSandboxUnavailable, match="pi is not on PATH"):
        SandboxedRunner(PiCliRunner(box), box).run(AgentRequest("x", str(worktree)))

    assert runner.calls == []


@pytest.mark.parametrize("where", ["relative", "home", "root", "missing", "symlink"])
def test_unsafe_worktrees_are_refused(tmp_path: Path, where: str) -> None:
    box, runner, worktree = sandbox(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(worktree)
    paths = {
        "relative": "run/integ/acme-fe",
        "home": HOME,
        "root": "/",
        "missing": str(tmp_path / "nope"),
        "symlink": str(link),
    }

    with pytest.raises(SandboxError):
        box(["pi"], cwd=paths[where])

    assert runner.calls == []


def test_without_a_working_directory_nothing_runs(tmp_path: Path) -> None:
    box, runner, _ = sandbox(tmp_path)

    with pytest.raises(SandboxError, match="working directory"):
        box(["pi"])

    assert runner.calls == []


# --------------------------------------------------------------------------- #
# Layout detection
# --------------------------------------------------------------------------- #


def fake_host(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A home with pi installed under ~/.pi/agent and node under ~/.nvm."""
    home = tmp_path / "home"
    agent = home / ".pi" / "agent"
    for name in ("bin", "install", "npm", "sessions", "extensions"):
        (agent / name).mkdir(parents=True)
    for name in ("auth.json", "settings.json", "mcp-auth.json"):
        (agent / name).write_text("{}", encoding="utf-8")
    (agent / "bin" / "pi").write_text("#!/bin/sh\n", encoding="utf-8")
    link_dir = home / ".local" / "bin"
    link_dir.mkdir(parents=True)
    (link_dir / "pi").symlink_to(agent / "bin" / "pi")
    node = home / ".nvm" / "versions" / "node" / "v22" / "bin" / "node"
    node.parent.mkdir(parents=True)
    node.write_text("", encoding="utf-8")
    return home, link_dir / "pi", node


def test_detect_binds_pi_state_by_allowlist_and_the_runtimes(tmp_path: Path) -> None:
    home, pi, node = fake_host(tmp_path)
    which = {"pi": str(pi), "node": str(node)}

    layout = detect_layout(str(home), which=which.get)

    agent = f"{home}/.pi/agent"
    assert layout.home == str(home)
    assert f"{agent}/bin" in layout.readonly
    assert f"{agent}/auth.json" in layout.readonly
    assert f"{agent}/settings.json" in layout.readonly
    assert f"{agent}/sessions" not in layout.readonly
    assert f"{agent}/mcp-auth.json" not in layout.readonly
    assert f"{agent}/models-store.json" not in layout.readonly  # absent here: not bound
    assert str(node.parent.parent) in layout.readonly  # the node prefix, ro
    assert str(home / ".local" / "bin") not in layout.readonly
    assert layout.path.split(":")[:2] == [f"{agent}/bin", str(node.parent)]
    assert "/usr" in layout.system
    assert "/etc" in layout.system


def test_detect_skips_runtimes_already_under_system_dirs(tmp_path: Path) -> None:
    home, pi, _ = fake_host(tmp_path)

    layout = detect_layout(str(home), which={"pi": str(pi), "node": "/usr/bin/node"}.get)

    assert not any(p.startswith("/usr") for p in layout.readonly)


def test_detect_without_pi_fails_closed(tmp_path: Path) -> None:
    home, _, _ = fake_host(tmp_path)

    with pytest.raises(SandboxError, match="pi is not on PATH"):
        detect_layout(str(home), which=lambda _name: None)


def test_pi_state_never_includes_sessions_or_mcp_credentials() -> None:
    assert "sessions" not in PI_STATE
    assert "mcp-auth.json" not in PI_STATE


def test_with_writable_subfolders_the_rest_of_the_worktree_is_read_only(tmp_path: Path) -> None:
    box, _, worktree = sandbox(tmp_path, writable=("tests",))
    wt = str(worktree)

    box.check(wt)
    argv = box.argv(wt, ["pi"])

    assert (worktree / "tests").is_dir()  # created on the host, so it can be bound
    binds = argv[argv.index("--tmpfs", argv.index("--tmpfs") + 1) + 2 : argv.index("--chdir")]
    assert binds[-6:] == ["--ro-bind", wt, wt, "--bind", f"{wt}/tests", f"{wt}/tests"]


@pytest.mark.parametrize("bad", ["link", "file"])
def test_a_writable_subfolder_that_is_not_a_real_folder_is_refused(
    tmp_path: Path, bad: str
) -> None:
    box, runner, worktree = sandbox(tmp_path, writable=("tests",))
    if bad == "link":
        (worktree / "tests").symlink_to(tmp_path)
    else:
        (worktree / "tests").write_text("x", encoding="utf-8")

    with pytest.raises(SandboxError, match="tests"):
        box(["pi"], cwd=str(worktree))

    assert runner.calls == []


@pytest.mark.parametrize("sub", ["", ".", "..", "/etc", "a/../..", "tests/../.."])
def test_writable_subfolders_must_stay_inside_the_worktree(sub: str) -> None:
    with pytest.raises(ValueError, match="writable"):
        BwrapSandbox(lambda: LAYOUT, writable=(sub,))


# --------------------------------------------------------------------------- #
# Opt-in: the real bubblewrap (HERDR_KIT_SANDBOX_IT=1)
# --------------------------------------------------------------------------- #

IT = os.environ.get("HERDR_KIT_SANDBOX_IT") == "1"


@pytest.mark.skipif(not IT, reason="set HERDR_KIT_SANDBOX_IT=1 to run the real bwrap probe")
def test_sandbox_isolation_with_the_real_bwrap(tmp_path: Path) -> None:
    owner_repo = tmp_path / "owner" / "Acme-fe"
    owner_repo.mkdir(parents=True)
    worktree = tmp_path / "run" / "integ" / "acme-fe"
    worktree.mkdir(parents=True)
    home = Path.home()
    hidden = [
        owner_repo,
        home / ".pi" / "agent" / "sessions",
        home / ".pi" / "agent" / "mcp-auth.json",
    ]
    hidden += [p for p in (home / ".ssh", home / "Desarrollo") if p.exists()]
    probe = " && ".join(
        [*(f"test ! -e '{p}'" for p in hidden), f"test -w '{worktree}'", "test ! -w /usr",
         f"touch '{worktree}/probe'", f"test -d '{home}/.pi/agent/bin'"]
    )  # fmt: skip
    box = BwrapSandbox(lambda: detect_layout(str(home)))

    result = box(["/usr/bin/bash", "-c", probe], cwd=str(worktree), timeout_s=30.0)

    assert result.returncode == 0, result.stderr
    assert (worktree / "probe").is_file()  # the one writable place, seen from outside


@pytest.mark.skipif(not IT, reason="set HERDR_KIT_SANDBOX_IT=1 to run the real bwrap probe")
def test_only_the_writable_subfolder_is_writable_with_the_real_bwrap(tmp_path: Path) -> None:
    worktree = tmp_path / "run" / "integ" / "acme-fe"
    (worktree / "node_modules" / "e2e").mkdir(parents=True)
    (worktree / "package.json").write_text("{}\n", encoding="utf-8")
    (worktree / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
    probe = " && ".join(
        [f"test -w '{worktree}/tests'", f"touch '{worktree}/tests/x.e2e.ts'",
         f"! touch '{worktree}/package.json'", f"! touch '{worktree}/new-file'",
         f"! touch '{worktree}/node_modules/e2e/index.js'", f"! rm '{worktree}/.git'",
         f"! mv '{worktree}/tests' '{worktree}/moved'"]
    )  # fmt: skip
    box = BwrapSandbox(lambda: detect_layout(str(Path.home())), writable=("tests",))

    result = box(["/usr/bin/bash", "-c", probe], cwd=str(worktree), timeout_s=30.0)

    assert result.returncode == 0, result.stderr
    assert (worktree / "tests" / "x.e2e.ts").is_file()
    assert (worktree / "package.json").read_text(encoding="utf-8") == "{}\n"
    assert not (worktree / "node_modules" / "e2e" / "index.js").exists()

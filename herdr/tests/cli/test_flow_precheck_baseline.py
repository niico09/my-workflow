"""With ``precheck_baseline`` a failure the base already has goes to the human."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.adapters.overlay_baseline import sweep_scratch
from herdr_kit.cli import _legacy_flow
from herdr_kit.cli._legacy_flow import candidate_hash
from herdr_kit.cli.exit_codes import EXIT_GATE, EXIT_OK
from herdr_kit.flow.domain.events import parse_log

if TYPE_CHECKING:
    from pathlib import Path


def _overlay_works() -> bool:
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        return False
    probe = [bwrap, "--dev-bind", "/", "/", "--overlay-src", "/usr", "--tmp-overlay", "/usr"]
    return subprocess.run([*probe, "true"], capture_output=True, check=False).returncode == 0


pytestmark = pytest.mark.skipif(not _overlay_works(), reason="bwrap cannot mount an overlay here")

# Fails on every line of `bad.txt`; the ignored `deps/` stands for node_modules.
LINT = "test -e deps/tool || { echo no tool; exit 127; }; echo junk > deps/cache; ! grep . bad.txt"


class Flow:
    """A real git checkout with a flow on it, driven through the watcher's cycle."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, enabled: bool) -> None:
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        self.state = FilesystemFlowState(tmp_path / "state", "demo")
        self.state.ensure()
        self.state.cwd_file.write_text(f"{self.repo}\n", encoding="utf-8")
        self.config = tmp_path / "flow.json"
        check = {"name": "lint", "cmd": ["sh", "-c", LINT]}
        entry = {
            "worker": "demo-dev",
            "gates": {"qa": "demo-qa"},
            "path": str(self.repo),
            "base_branch": "main",
            "pre_review_checks": [check],
        }
        defaults = {"max_rounds": 2, "timeout_ms": 1000, "precheck_baseline": enabled}
        self.config.write_text(json.dumps({"defaults": defaults, "repos": {"demo": entry}}))
        self.git("init", "-q", "-b", "main")
        self.drained: list[str] = []
        self.notices: list[str] = []
        self.gates: list[str] = []

        def drain(_args: object) -> int:
            self.drained += [path.read_text(encoding="utf-8") for path in self.state.pending()]
            return EXIT_OK

        def gate(*_args: object, **_kwargs: object) -> list[tuple[str, str]]:
            self.gates.append("woken")
            return [("qa", "stop here")]

        def notify(title: str, body: str) -> None:
            self.notices.append(f"{title}\n{body}")

        monkeypatch.setattr(_legacy_flow, "cmd_drain", drain)
        monkeypatch.setattr(_legacy_flow, "prompt_gates", gate)
        monkeypatch.setattr(_legacy_flow.HERDR, "notify", notify)

    def git(self, *args: str) -> None:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", "-C", str(self.repo), *who, *args], check=True)

    def commit_base(self, bad: str, *, deps: bool = True) -> None:
        self.write("bad.txt", bad)
        self.write(".gitignore", "deps/\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.git("switch", "-qc", "feature")
        if deps:
            (self.repo / "deps").mkdir()
            self.write("deps/tool", "tool\n")

    def write(self, name: str, text: str) -> None:
        (self.repo / name).write_text(text, encoding="utf-8")

    def args(self, **extra: Any) -> argparse.Namespace:
        return argparse.Namespace(
            config=str(self.config), state_dir=self.state.root.parent, repo="demo", **extra
        )

    def cycle(self) -> None:
        repo = {"name": "demo", "base": "demo", "max_rounds": 2, "gates": {"qa": "demo-qa"}}
        cwd = str(self.repo)
        _legacy_flow.run_cycle(  # pyright: ignore[reportUnknownMemberType]
            self.args(), repo, self.state, [], {}, cwd, candidate_hash(cwd), print, print
        )

    def results(self) -> list[str]:
        log = parse_log(self.state.events_file.read_text(encoding="utf-8"))
        return [event.result for event in log if event.action == "precheck"]


@pytest.fixture
def flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Flow:
    return Flow(tmp_path, monkeypatch, enabled=True)


def test_a_failure_the_base_has_stops_for_the_human(flow: Flow) -> None:
    flow.commit_base("old problem\n")
    flow.write("new.txt", "work\n")
    diff = candidate_hash(str(flow.repo))

    flow.cycle()

    assert (flow.drained, flow.gates) == ([], [])
    assert flow.state.round() == 0
    assert flow.state.pending() == []
    assert flow.state.processed_hash() == diff
    assert flow.results() == ["blocked"]
    [notice] = flow.notices
    assert "lint" in notice
    assert "herdr-flow precheck demo" in notice
    report = flow.state.precheck_hold_file.read_text(encoding="utf-8")
    assert "old problem" in report


def test_a_missing_tool_stops_for_the_human(flow: Flow) -> None:
    flow.commit_base("", deps=False)
    flow.write("new.txt", "work\n")

    flow.cycle()

    assert flow.drained == []
    assert flow.results() == ["blocked"]


@pytest.mark.parametrize("committed", [False, True])
def test_a_failure_the_diff_adds_goes_to_the_developer(flow: Flow, committed: bool) -> None:
    flow.commit_base("")
    flow.write("bad.txt", "new problem\n")
    if committed:
        flow.git("commit", "-qam", "round one")
    flow.write("new.txt", "work\n")

    flow.cycle()

    [finding] = flow.drained
    assert "new problem" in finding
    assert "base" not in finding
    assert flow.notices == []
    assert flow.results() == ["fail"]


def test_running_the_base_leaves_the_developers_tree_alone(flow: Flow) -> None:
    flow.commit_base("old problem\n")
    flow.write("bad.txt", "old problem\nuncommitted\n")
    flow.write("new.txt", "work\n")
    flow.git("add", "new.txt")
    index = (flow.repo / ".git/index").read_bytes()

    flow.cycle()

    assert (flow.repo / "bad.txt").read_text() == "old problem\nuncommitted\n"
    assert (flow.repo / "new.txt").read_text() == "work\n"
    assert (flow.repo / ".git/index").read_bytes() == index
    assert not list(flow.state.root.glob("baseline-*"))


def test_a_passing_precheck_gives_the_diff_back_to_the_watcher(flow: Flow) -> None:
    flow.commit_base("", deps=False)
    flow.write("new.txt", "work\n")
    flow.cycle()
    held = _legacy_flow.cmd_precheck(flow.args(dry_run=False, cwd=None))
    assert held == EXIT_GATE
    assert flow.state.processed_hash() is not None

    (flow.repo / "deps").mkdir()
    flow.write("deps/tool", "tool\n")
    fixed = _legacy_flow.cmd_precheck(flow.args(dry_run=False, cwd=None))

    assert fixed == EXIT_OK
    assert not flow.state.precheck_hold_file.exists()
    assert flow.state.processed_hash() is None


def test_without_the_setting_the_developer_gets_every_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = Flow(tmp_path, monkeypatch, enabled=False)
    flow.commit_base("old problem\n")
    flow.write("new.txt", "work\n")

    flow.cycle()

    assert len(flow.drained) == 1
    assert flow.results() == ["fail"]


def test_a_subdirectory_never_reverts_files_outside_the_overlay(flow: Flow) -> None:
    flow.commit_base("old problem\n")
    (flow.repo / "sub").mkdir()
    flow.write("sub/new.txt", "work\n")
    flow.write("bad.txt", "old problem\nuncommitted\n")

    _legacy_flow.cmd_precheck(flow.args(dry_run=False, cwd=str(flow.repo / "sub")))

    assert (flow.repo / "bad.txt").read_text() == "old problem\nuncommitted\n"


def test_only_the_failures_of_the_diff_are_the_developers(flow: Flow) -> None:
    config = json.loads(flow.config.read_text())
    config["repos"]["demo"]["pre_review_checks"].append(
        {"name": "types", "cmd": ["sh", "-c", "! grep . types.txt"]}
    )
    flow.config.write_text(json.dumps(config))
    flow.write("types.txt", "")
    flow.commit_base("old problem\n")
    flow.write("types.txt", "type error\n")

    flow.cycle()

    [finding] = flow.drained
    lint, types = finding.split("## types")
    assert "already fails on the base" in lint
    assert "already fails on the base" not in types
    assert flow.notices == []


def test_a_dependency_change_is_never_compared(flow: Flow) -> None:
    flow.commit_base("old problem\n")
    flow.write("package.json", "{}\n")

    flow.cycle()

    assert len(flow.drained) == 1
    assert flow.results() == ["fail"]


def test_a_submodule_change_is_never_compared(flow: Flow, tmp_path: Path) -> None:
    library = tmp_path / "library"
    subprocess.run(["git", "init", "-q", str(library)], check=True)
    who = ["git", "-C", str(library), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*who, "commit", "-q", "--allow-empty", "-m", "one"], check=True)
    flow.git("-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(library), "lib")
    flow.commit_base("old problem\n")
    inside = ["git", "-C", str(flow.repo / "lib"), *who[3:]]
    subprocess.run([*inside, "commit", "-q", "--allow-empty", "-m", "two"], check=True)

    flow.cycle()

    assert len(flow.drained) == 1
    assert flow.results() == ["fail"]


def test_a_linked_worktree_keeps_its_index(flow: Flow, tmp_path: Path) -> None:
    flow.commit_base("old problem\n")
    linked = tmp_path / "linked"
    flow.git("worktree", "add", "-q", "-b", "other", str(linked))
    main_checkout, flow.repo = flow.repo, linked
    (linked / "deps").mkdir()
    flow.write("deps/tool", "tool\n")
    flow.write("new.txt", "work\n")
    index = main_checkout / ".git/worktrees/linked/index"
    # Only the base run stages: the candidate has new.txt, the base does not.
    config = json.loads(flow.config.read_text())
    config["repos"]["demo"]["pre_review_checks"][0]["cmd"][2] = (
        "test -e new.txt || { echo x > staged.txt; git add staged.txt; }; ! grep . bad.txt"
    )
    flow.config.write_text(json.dumps(config))
    before = index.read_bytes()

    flow.cycle()

    assert flow.results() == ["blocked"]
    assert index.read_bytes() == before


@pytest.mark.parametrize("command", ["precheck", "review"])
def test_a_held_diff_that_now_fails_by_itself_goes_back_to_the_watcher(
    flow: Flow, command: str
) -> None:
    flow.commit_base("", deps=False)
    flow.write("bad.txt", "new problem\n")
    flow.cycle()
    assert flow.results() == ["blocked"]

    (flow.repo / "deps").mkdir()
    flow.write("deps/tool", "tool\n")
    if command == "precheck":
        code = _legacy_flow.cmd_precheck(flow.args(dry_run=False, cwd=None))
    else:
        code = _legacy_flow.cmd_review(flow.args(dry_run=False, role=None, serial=True))

    assert code == EXIT_GATE
    assert flow.state.processed_hash() is None


def test_a_flow_that_was_never_armed_can_still_run_its_prechecks(flow: Flow) -> None:
    flow.commit_base("old problem\n")
    flow.write("new.txt", "work\n")
    shutil.rmtree(flow.state.root)

    code = _legacy_flow.cmd_precheck(flow.args(dry_run=False, cwd=str(flow.repo)))

    assert code == EXIT_GATE
    assert flow.state.precheck_hold_file.exists()


def test_a_held_diff_leaves_no_warning_for_the_developer(flow: Flow) -> None:
    config = json.loads(flow.config.read_text())
    config["repos"]["demo"]["pre_review_checks"].append(
        {"name": "style", "cmd": ["sh", "-c", "echo ugly; exit 1"], "mode": "warn"}
    )
    flow.config.write_text(json.dumps(config))
    flow.commit_base("old problem\n")
    flow.write("new.txt", "work\n")

    flow.cycle()

    assert flow.state.pending() == []
    assert "ugly" in flow.state.precheck_hold_file.read_text(encoding="utf-8")


def test_scratch_left_by_a_killed_run_is_swept(tmp_path: Path) -> None:
    locked = tmp_path / "baseline-old" / "work" / "work"
    locked.mkdir(parents=True)
    locked.chmod(0)
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o755)
    read_only = tmp_path / "baseline-old" / "upper"
    read_only.mkdir()
    (read_only / "file").write_text("x", encoding="utf-8")
    (read_only / "link").symlink_to(outside)
    read_only.chmod(0o500)
    (tmp_path / "inbox").mkdir()

    sweep_scratch(tmp_path)

    assert sorted(path.name for path in tmp_path.iterdir()) == ["inbox", "outside"]
    assert outside.stat().st_mode & 0o777 == 0o755

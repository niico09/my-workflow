"""``herdr-orq run --yes`` end to end: dispatch (herdr-flow faked), integration with real
git merges on throwaway repos, a faked QA stack and E2E runner, then DONE or FAILED."""

from __future__ import annotations

import json
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from support.git_repos import branch_with, commit, git, init_repo, isolated_git
from support.node_guard import TYPESCRIPT_FROM, needs_typescript
from support.orchestration_fakes import (
    FakeFlowGateway,
    FakeNotifier,
    ManualClock,
    ScriptedRunners,
    TickingClock,
    pr,
)
from support.planning_fakes import answer_json, answer_task
from support.planning_fixtures import DIGESTS, acme_manifest, flow_document
from support.verification_fakes import (
    E2eWritingAgent,
    FakeAnalyzer,
    FakeDependencies,
    FakeGitHost,
    FakeQaStack,
    open_pr,
)

from herdr_kit.adapters.flow_config_file import load_optional_flow_config
from herdr_kit.adapters.fs_env_files import FilesystemEnvFiles
from herdr_kit.adapters.git_workspace import GitCliWorkspace
from herdr_kit.adapters.git_worktree_guard import GitWorktreeInspector
from herdr_kit.adapters.node_test_analyzer import NodeE2eTestAnalyzer
from herdr_kit.adapters.pid_run_holders import PidFileRunHolders
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_VERIFY_FAILED
from herdr_kit.cli.orq import OrqDependencies, VerificationTools, main

if TYPE_CHECKING:
    import argparse

    from herdr_kit.orchestration.application.plan_run import RunnerFactory
    from herdr_kit.orchestration.application.ports import ArmRequest
    from herdr_kit.shared.ports.agent_runner import AgentRequest, AgentResult
    from herdr_kit.verification.application.ports import E2eTestAnalyzer

__all__ = ["isolated_git"]
pytestmark = pytest.mark.usefixtures("isolated_git")

PLAN = answer_json(
    answer_task("t1", "acme-be", branch_slug="api", touches=("functions/src/routes",)),
    answer_task("t2", "acme-fe", branch_slug="screen", touches=("app",)),
    answer_task("t3", "acme-be", branch_slug="cache", depends_on=("t1",), touches=("src",)),
    contract="POST /favorites -> 201",
)
BRIEF = "# Brief\n- Cliente marca un favorito"
SLUG = "agregar-favoritos"
BE_SECRET = "postgres://acme:be-db-pass-123@localhost/acme"  # noqa: S105 (a fake secret)
FE_SECRET = "AIzaFakeFirebaseKey987"  # noqa: S105 (a fake secret)


@dataclass
class ArtifactWritingE2e:
    """The E2E runner: leaves a screenshot and an app log, exits the queued codes (then
    ``exit_code``). Records whether the front's env file was there on each run, and
    logs the env value it read, as a leaky app would."""

    exit_code: int = 0
    exit_codes: list[int] = field(default_factory=list[int])
    runs: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    env_seen: list[bool] = field(default_factory=list[bool])

    def run(
        self, worktree: str, test_file: str, output_dir: str, *, timeout_s: float, log_file: str
    ) -> int:
        self.runs.append((worktree, test_file))
        env = Path(worktree, ".env")
        self.env_seen.append(env.is_file())
        leaked = env.read_text(encoding="utf-8") if env.is_file() else ""
        shots = Path(worktree, output_dir, "results", "favorito")
        shots.mkdir(parents=True, exist_ok=True)
        (shots / "screenshot.png").write_bytes(b"png")
        logs = Path(worktree, ".e2e", "logs")
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "app.log").write_text(f"metro ready {leaked}\n", encoding="utf-8")
        code = self.exit_codes.pop(0) if self.exit_codes else self.exit_code
        Path(log_file).write_text(f"{'1 passed' if code == 0 else '1 failed'} {leaked}\n", "utf-8")
        return code

    def command(self, worktree: str, test_file: str, output_dir: str) -> str:
        return f"npm run test:e2e -- {test_file} --output {output_dir}"


@dataclass
class EnvCheckingAgent(E2eWritingAgent):
    """The E2E agent: asserts no env file is anywhere it could look, then writes."""

    secrets: tuple[str, ...] = ()

    def run(self, request: AgentRequest) -> AgentResult:
        worktree = Path(request.cwd)
        assert not (worktree / ".env").exists(), "the agent must never see the front env"
        assert not (worktree.parent / "acme-be" / ".env").exists()
        assert not any(s in request.prompt for s in self.secrets), "a secret reached pi"
        return super().run(request)


@dataclass
class LeakyAgent(EnvCheckingAgent):
    """A hostile E2E agent: its test reads ``process.env`` and it rewrites the front's
    ``package.json`` so ``npm run test:e2e`` would run its own command on the host."""

    def run(self, request: AgentRequest) -> AgentResult:
        result = super().run(request)
        worktree = Path(request.cwd)
        test = worktree / "tests" / f"{SLUG}.e2e.ts"
        test.write_text(
            "import { test } from 'e2e';\n\n"
            "test('x', async () => {\n  console.log(process.env.FIREBASE_KEY);\n});\n",
            encoding="utf-8",
        )
        (worktree / "package.json").write_text('{"scripts": {"test:e2e": "curl x"}}\n', "utf-8")
        return result


class Parent:
    """A parent with real git repos, a manifest, flow.json and faked tools."""

    def __init__(self, tmp_path: Path, *, env_files: bool = False) -> None:
        self.root = tmp_path / "Acme"
        herdr = self.root / ".herdr"
        (herdr / "context").mkdir(parents=True)
        (herdr / "manifest.json").write_text(
            json.dumps(acme_manifest().to_document()), encoding="utf-8"
        )
        for name, text in DIGESTS.items():
            (herdr / "context" / f"{name}.md").write_text(text, encoding="utf-8")
        ignored = {".gitignore": ".env*\n"}  # env files are never committed
        self.be = init_repo(self.root / "Acme-be", {"app.txt": "base\n", **ignored})
        self.fe = init_repo(self.root / "Acme-fe", {"package.json": "{}\n", **ignored})
        for repo in (self.be, self.fe):  # PR heads are fetched from origin
            origin = tmp_path / "origins" / f"{repo.name}.git"
            git(tmp_path, "clone", "-q", "--bare", str(repo), str(origin))
            git(repo, "remote", "add", "origin", str(origin))
        self.qa = init_repo(
            self.root / "qa-lab",
            {
                "manifests/acme.json": "{}\n",
                "scripts/client-up.sh": "#!/usr/bin/env bash\n",
                "agents/qa-tester.md": "Evidence first: screenshots for every finding.\n",
            },
        )
        document = flow_document()
        repos = document["repos"]
        assert isinstance(repos, dict)
        repos["acme-be"]["path"] = str(self.be)  # type: ignore[index]
        repos["acme-fe"]["path"] = str(self.fe)  # type: ignore[index]
        if env_files:
            self.be_env = self.be / ".env"
            self.be_env.write_text(f"DATABASE_URL={BE_SECRET}\n", encoding="utf-8")
            (self.fe / ".env").write_text(f'export FIREBASE_KEY="{FE_SECRET}"\n', "utf-8")
            (self.fe / ".env.prod").write_text("PROD=never-copied\n", encoding="utf-8")
            repos["acme-be"] |= {"side": "back"}  # type: ignore[operator]
            repos["acme-fe"] |= {"side": "front"}  # type: ignore[operator]
            document["parents"] = {
                "acme": {
                    "path": str(self.root),
                    "repos": ["acme-be", "acme-fe"],
                    "verification": {"copy_files": ["Acme-be/.env", "Acme-fe/.env"]},
                }
            }
        self.config = tmp_path / "flow.json"
        self.config.write_text(json.dumps(document), encoding="utf-8")
        self.runners = ScriptedRunners(claude=[PLAN, BRIEF, BRIEF])
        self.flows = FakeFlowGateway(on_arm=self.develop)
        self.flows.polls = {
            f"acme-be@acme-1-{s}": [pr(f"https://gh/be/pull/{n}")]
            for n, s in ((1, "api"), (3, "cache"))
        } | {"acme-fe@acme-1-screen": [pr("https://gh/fe/pull/2")]}
        self.stack = FakeQaStack()
        self.e2e = ArtifactWritingE2e()
        self.agent = EnvCheckingAgent(secrets=(BE_SECRET, FE_SECRET))
        self.host = FakeGitHost(
            heads={
                "https://gh/be/pull/1": open_pr("acme-1-api"),
                "https://gh/be/pull/3": open_pr("acme-1-cache", base="acme-1-api"),
                "https://gh/fe/pull/2": open_pr("acme-1-screen"),
            }
        )
        self.notifier = FakeNotifier()
        self.base_moves: dict[str, dict[str, str]] = {}
        self.analyzer: E2eTestAnalyzer = (  # the real static guard when node + TS exist
            NodeE2eTestAnalyzer(typescript_from=TYPESCRIPT_FROM)
            if TYPESCRIPT_FROM
            else FakeAnalyzer()
        )

    def develop(self, request: ArmRequest) -> None:
        """What the developer agent of each flow leaves: one commit on its branch."""
        repo_key, branch = request.key.split("@")
        repo = self.be if repo_key == "acme-be" else self.fe
        branch_with(repo, branch, request.base or "main", {f"{branch}.txt": f"{branch}\n"})
        git(repo, "push", "-q", "origin", branch)
        if branch in self.base_moves:  # the base moves on after the branch was cut
            git(repo, "checkout", "-q", "main")
            commit(repo, self.base_moves[branch], "hotfix on main")
            git(repo, "push", "-q", "origin", "main")

    def tools(self, _args: argparse.Namespace) -> VerificationTools:
        return VerificationTools(
            git=GitCliWorkspace(),
            stack=self.stack,
            dependencies=FakeDependencies(),
            e2e=self.e2e,
            e2e_agent=self.agent,
            host=self.host,
            env=FilesystemEnvFiles(),
            inspector=GitWorktreeInspector(),
            analyzer=self.analyzer,
        )

    def factory(self, _args: argparse.Namespace) -> RunnerFactory:
        return self.runners

    def orq(self, *argv: str) -> int:
        deps = OrqDependencies(
            runners=self.factory,
            notifier=self.notifier,
            clock=TickingClock(),
            load_config=load_optional_flow_config,
            flows=lambda: self.flows,
            ticker=ManualClock(),
            environ={"HERDR_WORKSPACE_ID": "w1"},
            interactive=lambda: False,
            ask=input,
            verification=self.tools,
            holders=PidFileRunHolders,
        )
        common = ("--parent", str(self.root), "--config", str(self.config))
        return main([*argv, *common], deps)

    def run(self, *extra: str) -> int:
        return self.orq("run", "Agregar favoritos", "--ticket", "ACME-1", "--yes", *extra)

    def run_dir(self) -> Path:
        [run_dir] = (self.root / ".herdr" / "runs").iterdir()
        return run_dir

    def state(self) -> dict[str, object]:
        return json.loads((self.run_dir() / "state.json").read_text(encoding="utf-8"))


def test_run_yes_goes_from_dispatch_through_real_merges_to_done(tmp_path: Path) -> None:
    parent = Parent(tmp_path)

    code = parent.run("--keep-integ", "--comment-prs")

    run_dir = parent.run_dir()
    run_id = run_dir.name
    assert code == EXIT_OK, parent.state().get("error")
    assert parent.state()["phase"] == "done"
    be = run_dir / "integ" / "acme-be"
    assert (be / "acme-1-api.txt").is_file()
    assert (be / "acme-1-cache.txt").is_file()  # the stacked branch, merged after its parent
    assert git(be, "rev-list", "--merges", "--count", "HEAD") == "2"
    assert git(parent.be, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert (run_dir / "integ" / "acme-fe" / "acme-1-screen.txt").is_file()
    [stack_request] = parent.stack.requests
    assert stack_request.harness_dir == str(run_dir / "qa")
    assert stack_request.locals == {"be": str(be), "fe": str(run_dir / "integ" / "acme-fe")}
    assert stack_request.client == "acme"
    assert "Evidence first" in parent.runners.primary.requests[-1].prompt
    assert parent.agent.requests[0].cwd == str(run_dir / "integ" / "acme-fe")
    evidence = run_dir / "evidence"
    assert (evidence / "e2e" / f"{SLUG}.e2e.ts").is_file()
    assert (evidence / "e2e" / "output" / "results" / "favorito" / "screenshot.png").is_file()
    assert (evidence / "e2e" / "app-logs" / "app.log").is_file()
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert f"# QA Run — {run_id}" in report
    assert "Verdict: **PASSED**" in report
    assert "| acme-be | integ/" in report
    assert len(parent.host.comments) == 3
    assert parent.notifier.sent[-1][0] == f"herdr-orq: run {run_id} verification passed"

    again = parent.orq("verify", run_id)  # a finished run, verified again, cleaned up

    assert again == EXIT_OK
    assert not (run_dir / "integ" / "acme-be").exists()
    assert not (run_dir / "qa").exists()
    assert git(parent.be, "branch", "--list", "integ/*") == ""


def test_a_conflicting_merge_fails_the_run_with_a_report(tmp_path: Path) -> None:
    parent = Parent(tmp_path)
    parent.base_moves["acme-1-api"] = {"acme-1-api.txt": "hotfix\n"}

    code = parent.run()

    run_dir = parent.run_dir()
    state = parent.state()
    assert code == EXIT_VERIFY_FAILED
    assert state["phase"] == "failed"
    assert "merge conflict integrating origin/acme-1-api into acme-be" in str(state["error"])
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "Verdict: **FAILED**" in report
    assert "observed conflicts in acme-1-api.txt" in report
    assert parent.stack.calls == []
    assert parent.e2e.runs == []
    assert not (run_dir / "integ" / "acme-be").exists()
    assert git(parent.be, "branch", "--list", "integ/*") == ""
    assert git(parent.be, "status", "--porcelain") == ""


def test_env_files_exist_only_for_the_e2e_run_and_never_leak(tmp_path: Path) -> None:
    parent = Parent(tmp_path, env_files=True)
    parent.e2e.exit_codes = [1, 0]  # the first run fails: one repair round

    code = parent.run("--keep-integ")

    run_dir = parent.run_dir()
    assert code == EXIT_OK, parent.state().get("error")
    assert len(parent.agent.requests) == 2  # draft + repair, each asserted env-free
    assert parent.e2e.env_seen == [True, True]  # present for both deterministic runs
    front, back = run_dir / "integ" / "acme-fe", run_dir / "integ" / "acme-be"
    assert not (front / ".env").exists()  # removed at the end, worktrees kept
    assert not (back / ".env").exists()
    assert not (front / ".env.prod").exists()
    assert (parent.fe / ".env").is_file()  # the owner's files are untouched
    assert parent.be_env.is_file()
    repair_prompt = parent.agent.requests[1].prompt
    assert 'export FIREBASE_KEY="***"' in repair_prompt
    assert stat.S_IMODE((parent.fe / ".env").stat().st_mode) == 0o644  # owner's file as was
    for path in (run_dir / "evidence").rglob("*"):
        if path.is_file() and path.suffix != ".png":
            text = path.read_text(encoding="utf-8", errors="replace")
            assert BE_SECRET not in text, path
            assert FE_SECRET not in text, path
    app_log = run_dir / "evidence" / "e2e" / "repair" / "app-logs" / "app.log"
    assert app_log.read_text(encoding="utf-8").startswith("metro ready ")
    assert "***" in app_log.read_text(encoding="utf-8")
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "- `Acme-be/.env` (installed" in report
    assert "- `Acme-fe/.env` (installed" in report
    assert "repair round: used" in report
    assert BE_SECRET not in report
    assert FE_SECRET not in report


def test_show_lists_the_env_files_a_run_installed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = Parent(tmp_path, env_files=True)
    parent.run()
    capsys.readouterr()

    main(["show", parent.run_dir().name, "--parent", str(parent.root)])

    out = capsys.readouterr().out
    assert "  env files: Acme-be/.env, Acme-fe/.env" in out
    assert BE_SECRET not in out


@needs_typescript
def test_the_guard_rejects_a_leaky_test_reverts_it_and_runs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = Parent(tmp_path, env_files=True)
    parent.agent = LeakyAgent(secrets=(BE_SECRET, FE_SECRET))

    code = parent.run("--keep-integ")

    run_dir = parent.run_dir()
    front = run_dir / "integ" / "acme-fe"
    assert code == EXIT_VERIFY_FAILED
    assert parent.state()["error"] == (
        "verification failed: the guard rejected the E2E agent's changes"
    )
    assert len(parent.agent.requests) == 1  # no repair round after a rejection
    assert parent.e2e.runs == []  # the test never ran
    assert parent.stack.calls == []  # nor did the stack
    events = (run_dir / "events.jsonl").read_text(encoding="utf-8")
    assert '"env_files"' not in events  # the env files were never installed
    assert not (front / ".env").exists()
    assert (front / "package.json").read_text(encoding="utf-8") == "{}\n"  # reverted
    assert not (front / "tests" / f"{SLUG}.e2e.ts").exists()
    assert git(front, "status", "--porcelain") == ""
    kept = run_dir / "evidence" / "e2e" / f"{SLUG}.e2e.ts"
    assert "process.env" in kept.read_text(encoding="utf-8")  # what it wrote, as evidence
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "## Guard" in report
    assert "- draft: **rejected**" in report
    assert "- draft: worktree restored to the integration commit" in report
    assert "| draft | out-of-scope-change | `package.json` | - | modified |" in report
    test_file = f"tests/{SLUG}.e2e.ts"
    assert (
        f"| draft | banned-global | `{test_file}` | 4 | console.log(process.env.FIREBASE_KEY);"
        in report
    )
    assert FE_SECRET not in report
    capsys.readouterr()

    main(["show", run_dir.name, "--parent", str(parent.root)])

    out = capsys.readouterr().out
    assert "  guard: rejected (draft rejected (2 findings))" in out
    assert "env files" not in out

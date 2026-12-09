"""VerifyRun: INTEGRATING -> VERIFYING -> DONE/FAILED, with a report every time."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from support.harness import builtin_harness
from support.orchestration_fakes import FakeNotifier, InMemoryRunStore, TickingClock
from support.planning_fakes import ScriptedRunner
from support.planning_fixtures import plan, task
from support.verification_fakes import (
    FakeAnalyzer,
    FakeDependencies,
    FakeE2eExecutor,
    FakeEnvFiles,
    FakeEvidence,
    FakeGitHost,
    FakeGitWorkspace,
    FakeInspector,
    FakeQaStack,
    open_pr,
)

from herdr_kit.flow.domain.copy_files import EnvCopy
from herdr_kit.orchestration.domain.run import RunEvent, RunId, RunPhase, RunState, TaskRecord
from herdr_kit.orchestration.domain.schedule import TaskStatus
from herdr_kit.shared.ports.agent_runner import AgentResult, AgentUsage
from herdr_kit.verification.application.e2e import RunE2e
from herdr_kit.verification.application.guard import GuardE2eTest
from herdr_kit.verification.application.integrate import IntegrateRun
from herdr_kit.verification.application.ports import (
    DependencyError,
    EnvFilesError,
    GitHostError,
    PortsBusyError,
    StackRequest,
)
from herdr_kit.verification.application.stack import RunStack
from herdr_kit.verification.application.verify_run import (
    VerificationSteps,
    VerifyRun,
    VerifySettings,
)
from herdr_kit.verification.domain.guard import ChangeKind, GuardFinding, PathEntry
from herdr_kit.verification.domain.integration import DevRepo
from herdr_kit.verification.domain.stack import QaTarget

if TYPE_CHECKING:
    from herdr_kit.shared.ports.agent_runner import AgentRequest

NOW = datetime(2026, 11, 27, 2, 15, 9, tzinfo=UTC)
RUN_ID = RunId.new(NOW, "favoritos")
RUN_DIR = f"/runs/{RUN_ID}"
FRONT = f"{RUN_DIR}/integ/acme-fe"
TEST = f"{FRONT}/tests/favoritos.e2e.ts"
BE = DevRepo("acme-be", "/w/Acme-be", "main", side="back")
FE = DevRepo("acme-fe", "/w/Acme-fe", "main", side="front", e2e=True)
QA = QaTarget("qa-lab", "/w/qa-lab", "acme", "scripts/client-up.sh")
PLAN = plan(
    task("api", "acme-be", branch="acme-1-api"),
    task("cache", "acme-be", branch="acme-1-cache", depends_on=("api",)),
    task("screen", "acme-fe", branch="acme-1-screen", depends_on=("api",)),
)
URLS = {"api": "https://gh/be/pull/1", "cache": "https://gh/be/pull/2", "screen": "https://gh/fe/3"}
ENV_FILES = (EnvCopy("acme-be", "Acme-be/.env", ".env"), EnvCopy("acme-fe", "Acme-fe/.env", ".env"))
SECRET = "sk_test_9f8e7d6c5b4a"  # noqa: S105 (a fake secret)


@dataclass
class World:
    store: InMemoryRunStore = field(default_factory=InMemoryRunStore)
    git: FakeGitWorkspace = field(default_factory=FakeGitWorkspace)
    deps: FakeDependencies = field(default_factory=FakeDependencies)
    stack: FakeQaStack = field(default_factory=FakeQaStack)
    planner: ScriptedRunner = field(default_factory=lambda: ScriptedRunner(["# Brief"]))
    pi: ScriptedRunner = field(default_factory=lambda: ScriptedRunner(["done", "fixed"], "pi"))
    executor: FakeE2eExecutor = field(default_factory=FakeE2eExecutor)
    evidence: FakeEvidence = field(default_factory=FakeEvidence)
    host: FakeGitHost = field(
        default_factory=lambda: FakeGitHost(
            heads={URLS[t.id]: open_pr(t.branch) for t in PLAN.tasks}
        )
    )
    notifier: FakeNotifier = field(default_factory=FakeNotifier)
    env: FakeEnvFiles = field(default_factory=FakeEnvFiles)
    inspector: FakeInspector = field(default_factory=FakeInspector)
    analyzer: FakeAnalyzer = field(default_factory=FakeAnalyzer)

    def __post_init__(self) -> None:
        self.evidence.existing.add(TEST)

    def use_case(self, **settings: object) -> VerifyRun:
        steps = VerificationSteps(
            integrate=IntegrateRun(self.git, self.host),
            dependencies=self.deps,
            stack=RunStack(self.git, self.stack, timeout_s=600.0),
            e2e=RunE2e(
                self.planner,
                self.pi,
                self.executor,
                guard=GuardE2eTest(self.inspector, self.analyzer),
                timeout_s=900.0,
                harness=builtin_harness(),
            ),
            env=self.env,
        )
        options: dict[str, object] = {"repos": (BE, FE), "qa": QA, **settings}
        return VerifyRun(
            self.store,
            steps,
            evidence=lambda _run_dir: self.evidence,
            host=self.host,
            notifier=self.notifier,
            wall=TickingClock(),
            settings=VerifySettings(**options),  # type: ignore[arg-type]
        )

    def integrating(self) -> RunState:
        state = RunState.start(RUN_ID, "/w", "Agregar favoritos", "ACME-1", NOW)
        self.store.create(state)
        self.store.save_plan(RUN_ID, PLAN)
        records = {
            t.id: TaskRecord(TaskStatus.PR_OPEN, f"{t.repo}@{t.branch}", "1x", "main", URLS[t.id])
            for t in PLAN.tasks
        }
        state = state.with_tasks(records, NOW)
        for event in (
            RunEvent.PLANNED,
            RunEvent.DISPATCH_STARTED,
            RunEvent.DISPATCHED,
            RunEvent.TASKS_READY,
        ):
            state = state.advance(event, NOW)
        self.store.save(state)
        return state

    def phases(self) -> list[str]:
        return [e.detail["to"] for e in self.store.journal[RUN_ID] if e.kind == "transition"]


def test_a_clean_run_is_integrated_stacked_tested_reported_and_cleaned_up() -> None:
    world = World()

    done = world.use_case().run(world.integrating())

    assert done.phase is RunPhase.DONE
    assert done.error is None
    assert world.store.states[RUN_ID].phase is RunPhase.DONE
    assert world.phases() == ["verifying", "done"]
    merges = [op[2] for op in world.git.ops if op[0] == "merge"]
    assert merges == ["origin/acme-1-api", "origin/acme-1-cache", "origin/acme-1-screen"]
    assert world.deps.installed == [f"{RUN_DIR}/integ/acme-be", FRONT]
    assert world.stack.calls == ["prepare", "start", "stop"]
    assert world.stack.requests[0].project == f"herdr-{RUN_ID}"
    assert world.pi.requests[0].cwd == FRONT
    report = world.store.reports[RUN_ID]
    assert "Verdict: **PASSED**" in report
    assert "| screen | acme-fe | acme-1-screen | main | https://gh/fe/3 |" in report
    discarded = [op[1] for op in world.git.ops if op[0] == "discard"]
    assert discarded[-3:] == [f"{RUN_DIR}/qa", f"{RUN_DIR}/integ/acme-be", FRONT]
    assert world.host.comments == []
    assert world.notifier.sent[-1][0] == f"herdr-orq: run {RUN_ID} verification passed"


def test_the_ref_merged_for_each_task_is_journaled_with_its_stack_top_flag() -> None:
    world = World()
    world.host.heads[URLS["cache"]] = open_pr("acme-1-cache-part3", base="acme-1-cache-part2")

    world.use_case().run(world.integrating())

    refs = [e.detail for e in world.store.journal[RUN_ID] if e.kind == "integration_ref"]
    assert refs == [
        {"task": "api", "pr": URLS["api"], "ref": "origin/acme-1-api", "stack_top": "no"},
        {
            "task": "cache",
            "pr": URLS["cache"],
            "ref": "origin/acme-1-cache-part3",
            "stack_top": "yes",
        },
        {"task": "screen", "pr": URLS["screen"], "ref": "origin/acme-1-screen", "stack_top": "no"},
    ]
    report = world.store.reports[RUN_ID]
    assert f"| cache | {URLS['cache']} | origin/acme-1-cache-part3 | yes |" in report


def test_a_stack_top_that_cannot_be_fetched_fails_the_run_with_a_finding() -> None:
    world = World(git=FakeGitWorkspace(unfetchable={"acme-1-cache-part3"}))
    world.host.heads[URLS["cache"]] = open_pr("acme-1-cache-part3")

    failed = world.use_case().run(world.integrating())

    assert failed.phase is RunPhase.FAILED
    assert failed.error is not None
    assert "task cache could not be integrated: could not fetch acme-1-cache-part3" in (
        failed.error
    )
    assert ("merge", f"{RUN_DIR}/integ/acme-be", "acme-1-cache") not in world.git.ops
    assert world.stack.calls == []


def test_comment_prs_posts_one_short_summary_per_pr() -> None:
    world = World()

    world.use_case(comment_prs=True).run(world.integrating())

    assert [url for url, _ in world.host.comments] == list(URLS.values())
    assert all("passed" in body for _, body in world.host.comments)


def test_a_failing_comment_is_only_a_note() -> None:
    world = World()
    world.host.error = GitHostError("gh: not logged in")

    done = world.use_case(comment_prs=True).run(world.integrating())

    assert done.phase is RunPhase.DONE
    assert "gh: not logged in" in world.store.reports[RUN_ID]


def test_a_conflict_fails_the_run_before_any_stack_and_reports_it() -> None:
    world = World(git=FakeGitWorkspace(conflicts={"origin/acme-1-cache": ("src/cache.ts",)}))

    failed = world.use_case().run(world.integrating())

    assert failed.phase is RunPhase.FAILED
    assert failed.error == (
        "verification failed: merge conflict integrating origin/acme-1-cache into acme-be"
    )
    assert world.phases() == ["failed"]
    assert world.stack.calls == []
    assert world.pi.requests == []
    assert "src/cache.ts" in world.store.reports[RUN_ID]
    assert world.git.ops[-1] == ("discard", FRONT, f"integ/{RUN_ID}")


def test_keep_integ_keeps_every_worktree() -> None:
    world = World()

    world.use_case(keep_integ=True).run(world.integrating())

    assert world.git.ops[-1][0] != "discard"
    assert [op for op in world.git.ops if op[0] == "discard" and "integ" in op[1]] == [
        ("discard", f"{RUN_DIR}/integ/acme-be", f"integ/{RUN_ID}"),
        ("discard", FRONT, f"integ/{RUN_ID}"),
    ]  # only the leftovers check before integrating


def test_a_busy_port_fails_the_stack_and_skips_the_e2e_run() -> None:
    world = World(stack=FakeQaStack(prepare_error=PortsBusyError((4000,))))

    failed = world.use_case().run(world.integrating())

    assert failed.phase is RunPhase.FAILED
    assert "the QA stack did not come up" in (failed.error or "")
    assert len(world.pi.requests) == 1  # the test was drafted before the stack
    assert world.executor.runs == []
    assert world.stack.calls == ["prepare", "stop"]


def test_a_failing_e2e_fails_the_run_after_one_repair_round() -> None:
    world = World(executor=FakeE2eExecutor(exit_code=1))

    failed = world.use_case().run(world.integrating())

    assert failed.phase is RunPhase.FAILED
    assert len(world.executor.runs) == 2
    assert len(world.pi.requests) == 2
    assert world.phases() == ["verifying", "failed"]
    assert world.notifier.sent[-1][0] == f"herdr-orq: run {RUN_ID} verification failed"


def test_a_dependency_install_failure_fails_and_still_cleans_up() -> None:
    world = World(deps=FakeDependencies(error=DependencyError("npm ci exited 1")))

    failed = world.use_case().run(world.integrating())

    assert failed.phase is RunPhase.FAILED
    assert failed.error == "verification failed: npm ci exited 1"
    assert world.git.ops[-1] == ("discard", FRONT, f"integ/{RUN_ID}")


def test_a_finished_run_can_be_verified_again() -> None:
    world = World(executor=FakeE2eExecutor(exit_code=1))
    failed = world.use_case().run(world.integrating())
    world.executor.exit_code = 0
    world.planner.answers.append("# Brief")
    world.pi.answers.append("done")

    done = world.use_case().run(failed)

    assert done.phase is RunPhase.DONE
    assert world.phases()[-3:] == ["integrating", "verifying", "done"]


def test_a_new_verification_drops_the_evidence_of_the_previous_one() -> None:
    world = World(executor=FakeE2eExecutor(exit_code=1))
    failed = world.use_case().run(world.integrating())
    assert any(name.startswith("e2e/repair/") for name in world.evidence.files())
    world.executor.exit_code = 0
    world.planner.answers.append("# Brief")
    world.pi.answers.append("done")

    world.use_case().run(failed)

    assert not any(name.startswith("e2e/repair/") for name in world.evidence.files())


def test_a_run_still_waiting_for_prs_is_refused() -> None:
    world = World()
    state = world.integrating()
    waiting = RunState.start(RUN_ID, "/w", "x", None, NOW).with_tasks(state.tasks, NOW)

    with pytest.raises(ValueError, match="nothing to verify"):
        world.use_case().run(waiting)


def test_without_qa_harness_and_front_only_the_integration_is_verified() -> None:
    world = World()

    done = world.use_case(qa=None, repos=(BE, DevRepo("acme-fe", "/w/Acme-fe", "main"))).run(
        world.integrating()
    )

    assert done.phase is RunPhase.DONE
    assert world.stack.calls == []
    assert world.pi.requests == []
    report = world.store.reports[RUN_ID]
    assert "- skipped: no QA harness" in report
    assert "**skipped** — no frontend repo with an E2E runner" in report


# --------------------------------------------------------------------------- #
# Env isolation (Option B): the agent never sees env files; they exist only while
# the stack and the deterministic E2E run need them.
# --------------------------------------------------------------------------- #


@dataclass
class TimelineAgent:
    """pi, recording whether env files were present when it ran."""

    env: FakeEnvFiles
    timeline: list[str]
    answers: list[str] = field(default_factory=lambda: ["drafted", "repaired"])
    requests: list[AgentRequest] = field(default_factory=list["AgentRequest"])

    @property
    def backend(self) -> str:
        return "pi"

    @property
    def supports_path_denies(self) -> bool:
        return False

    def run(self, request: AgentRequest) -> AgentResult:
        self.timeline.append(f"agent(env={'on' if self.env.present else 'off'})")
        self.requests.append(request)
        return AgentResult(self.answers.pop(0), "pi")


@dataclass
class TimelineStack(FakeQaStack):
    timeline: list[str] = field(default_factory=list[str])

    def start(self, request: StackRequest) -> None:
        self.timeline.append("stack+")
        super().start(request)

    def stop(self, request: StackRequest) -> list[str]:
        self.timeline.append("stack-")
        return super().stop(request)


@dataclass
class TimelineExecutor:
    """The E2E runner: exits with the queued codes, logs a line holding the secret."""

    env: FakeEnvFiles
    evidence: FakeEvidence
    timeline: list[str]
    exit_codes: list[int] = field(default_factory=lambda: [0])
    interrupt: bool = False
    runs: int = 0

    def run(
        self, worktree: str, test_file: str, output_dir: str, *, timeout_s: float, log_file: str
    ) -> int:
        self.timeline.append(f"e2e(env={'on' if self.env.present else 'off'})")
        self.runs += 1
        if self.interrupt:
            raise KeyboardInterrupt
        log = f"POST /login 401 with key {SECRET}\nselector #fav not found\n"
        self.evidence.kept[log_file.removeprefix("/evidence/")] = log
        return self.exit_codes.pop(0)

    def command(self, worktree: str, test_file: str, output_dir: str) -> str:
        return f"npm run test:e2e -- {test_file}"


def isolated_world(exit_codes: list[int], **env: object) -> tuple[World, list[str]]:
    timeline: list[str] = []
    fake_env = FakeEnvFiles(secrets=frozenset({SECRET}), timeline=timeline, **env)  # type: ignore[arg-type]
    evidence = FakeEvidence()
    world = World(env=fake_env, evidence=evidence, stack=TimelineStack(timeline=timeline))
    world.pi = TimelineAgent(fake_env, timeline)  # type: ignore[assignment]
    world.executor = TimelineExecutor(fake_env, evidence, timeline, exit_codes)  # type: ignore[assignment]
    return world, timeline


def test_the_agent_drafts_without_env_files_and_the_e2e_runs_with_them() -> None:
    world, timeline = isolated_world([0])

    done = world.use_case(env_files=ENV_FILES).run(world.integrating())

    assert done.phase is RunPhase.DONE
    assert timeline == ["agent(env=off)", "env+", "stack+", "e2e(env=on)", "stack-", "env-"]
    assert world.env.installs == [("Acme-be/.env", "Acme-fe/.env")]
    report = world.store.reports[RUN_ID]
    assert "`Acme-be/.env`" in report
    assert "`Acme-fe/.env`" in report
    assert "repair round: not used" in report
    journal = [e for e in world.store.journal[RUN_ID] if e.kind == "env_files"]
    assert journal[0].detail == {"installed": "Acme-be/.env, Acme-fe/.env"}


def test_a_failed_run_gets_one_repair_round_without_env_and_with_a_redacted_log() -> None:
    world, timeline = isolated_world([1, 0])

    done = world.use_case(env_files=ENV_FILES).run(world.integrating())

    assert done.phase is RunPhase.DONE
    assert timeline == [
        "agent(env=off)",
        "env+",
        "stack+",
        "e2e(env=on)",
        "env-",
        "agent(env=off)",
        "env+",
        "e2e(env=on)",
        "stack-",
        "env-",
    ]
    agent = world.pi
    assert isinstance(agent, TimelineAgent)
    assert all(SECRET not in r.prompt for r in agent.requests)
    assert "POST /login 401 with key ***" in agent.requests[1].prompt
    assert "repair round: used" in world.store.reports[RUN_ID]


def test_only_one_repair_round_and_the_deterministic_verdict_stands() -> None:
    world, timeline = isolated_world([1, 1])

    failed = world.use_case(env_files=ENV_FILES).run(world.integrating())

    assert failed.phase is RunPhase.FAILED
    assert timeline.count("e2e(env=on)") == 2
    assert timeline.count("agent(env=off)") == 2
    assert timeline[-1] == "env-"


def test_evidence_and_report_never_keep_a_secret() -> None:
    world, _ = isolated_world([1, 1])
    world.stack.stop_notes.append(f"compose said {SECRET}")

    world.use_case(env_files=ENV_FILES).run(world.integrating())

    assert world.evidence.kept["e2e/run.log"].startswith("POST /login 401 with key ***")
    assert all(SECRET not in text for text in world.evidence.kept.values())
    assert SECRET not in world.store.reports[RUN_ID]
    assert all(SECRET not in body for _, body in world.notifier.sent)


def test_an_env_install_failure_fails_before_the_stack_and_cleans_up() -> None:
    world, timeline = isolated_world([0], error=EnvFilesError("Acme-fe/.env: cannot read"))

    failed = world.use_case(env_files=ENV_FILES).run(world.integrating())

    assert failed.phase is RunPhase.FAILED
    assert failed.error == "verification failed: Acme-fe/.env: cannot read"
    assert timeline == ["agent(env=off)", "env+"]  # the port rolls a failed install back
    assert world.env.present is False


def test_an_interrupt_still_stops_the_stack_and_removes_the_env_files() -> None:
    world, timeline = isolated_world([0])
    executor = world.executor
    assert isinstance(executor, TimelineExecutor)
    executor.interrupt = True

    with pytest.raises(KeyboardInterrupt):
        world.use_case(env_files=ENV_FILES).run(world.integrating())

    assert timeline[-2:] == ["stack-", "env-"]
    assert world.env.present is False


def test_without_an_allowlist_nothing_is_installed() -> None:
    world, timeline = isolated_world([0])

    world.use_case().run(world.integrating())

    assert world.env.installs == []
    assert "env+" not in timeline
    assert "- none" in world.store.reports[RUN_ID].split("## Env files")[1]


LEAK = GuardFinding("banned-global", "tests/favoritos.e2e.ts", 7, "process.env.SECRET")


def test_a_guard_rejection_of_the_draft_installs_no_env_and_runs_nothing() -> None:
    world, timeline = isolated_world([0])
    world.inspector.changed = (PathEntry("package.json", ChangeKind.MODIFIED, "d1"),)
    world.analyzer.findings = [(LEAK,)]

    failed = world.use_case(env_files=ENV_FILES).run(world.integrating())

    assert failed.phase is RunPhase.FAILED
    assert failed.error == "verification failed: the guard rejected the E2E agent's changes"
    assert timeline == ["agent(env=off)"]  # no env, no stack, no E2E run
    assert world.env.installs == []
    assert world.inspector.calls[-1] == "restore"
    report = world.store.reports[RUN_ID]
    assert "## Guard" in report
    assert "| draft | out-of-scope-change | `package.json` | - | modified |" in report
    assert "| draft | banned-global | `tests/favoritos.e2e.ts` | 7 | process.env.SECRET |" in report
    [guard] = [e for e in world.store.journal[RUN_ID] if e.kind == "guard"]
    assert guard.detail == {"verdict": "rejected", "rounds": "draft rejected (2 findings)"}


def test_a_guard_rejection_of_the_repair_stops_before_the_env_comes_back() -> None:
    world, timeline = isolated_world([1, 0])
    world.analyzer.findings = [(), (LEAK,)]

    failed = world.use_case(env_files=ENV_FILES).run(world.integrating())

    assert failed.phase is RunPhase.FAILED
    assert timeline == [
        "agent(env=off)",
        "env+",
        "stack+",
        "e2e(env=on)",
        "env-",
        "agent(env=off)",
        "stack-",
    ]  # the env files never came back after the rejected repair
    assert len(world.pi.requests) == 2  # no third round after a rejection
    [guard] = [e for e in world.store.journal[RUN_ID] if e.kind == "guard"]
    assert guard.detail["rounds"] == "draft passed; repair rejected (1 finding)"


def journaled(world: World, kind: str) -> list[dict[str, str]]:
    return [dict(e.detail) for e in world.store.journal[RUN_ID] if e.kind == kind]


def test_a_conflict_journals_where_it_happened_and_which_files() -> None:
    world = World(git=FakeGitWorkspace(conflicts={"origin/acme-1-cache": ("src/cache.ts", "a.ts")}))

    world.use_case().run(world.integrating())

    assert journaled(world, "integration_failed") == [
        {
            "cause": "conflict",
            "repo": "acme-be",
            "branch": "origin/acme-1-cache",
            "files": "src/cache.ts, a.ts",
        }
    ]
    assert journaled(world, "e2e_result") == []


def test_a_refused_pr_journals_the_repo_the_task_the_pr_and_the_reason() -> None:
    world = World(git=FakeGitWorkspace(unfetchable={"acme-1-cache-part3"}))
    world.host.heads[URLS["cache"]] = open_pr("acme-1-cache-part3")

    world.use_case().run(world.integrating())

    [failure] = journaled(world, "integration_failed")
    assert failure["cause"] == "refused"
    assert (failure["repo"], failure["task"], failure["pr"]) == ("acme-be", "cache", URLS["cache"])
    assert "could not fetch acme-1-cache-part3" in failure["detail"]


def test_a_run_that_cannot_plan_its_integration_journals_the_error() -> None:
    world = World()
    state = world.integrating()
    broken = state.with_tasks({"api": TaskRecord(TaskStatus.DEVELOPING)}, NOW)

    world.use_case().run(broken)

    [failure] = journaled(world, "integration_failed")
    assert failure["cause"] == "error"
    assert "task api is developing" in failure["detail"]


def test_a_successful_integration_and_a_dependency_failure_are_not_integration_failures() -> None:
    world = World(deps=FakeDependencies(error=DependencyError("npm ci exited 1")))

    world.use_case().run(world.integrating())

    assert journaled(world, "integration_failed") == []


def test_a_test_that_passes_at_the_first_run_needs_no_repair() -> None:
    world = World()

    world.use_case().run(world.integrating())

    assert journaled(world, "e2e_result") == [
        {"first_run": "passed", "first_exit_code": "0", "repair": "not_needed", "final": "passed"}
    ]


def test_a_test_the_repair_round_fixed_is_recorded_attempt_by_attempt() -> None:
    world, _ = isolated_world([1, 0])

    world.use_case(env_files=ENV_FILES).run(world.integrating())

    assert journaled(world, "e2e_result") == [
        {
            "first_run": "failed",
            "first_exit_code": "1",
            "repair": "passed",
            "repair_exit_code": "0",
            "final": "passed",
        }
    ]


def test_a_test_the_repair_round_could_not_fix_is_recorded_as_failed_twice() -> None:
    world = World(executor=FakeE2eExecutor(exit_code=1))

    world.use_case().run(world.integrating())

    [result] = journaled(world, "e2e_result")
    assert result["first_run"] == result["repair"] == result["final"] == "failed"
    assert result["repair_exit_code"] == "1"


def test_a_guard_rejection_of_the_draft_is_recorded_as_never_run() -> None:
    world, _ = isolated_world([0])
    world.analyzer.findings = [(LEAK,)]

    world.use_case(env_files=ENV_FILES).run(world.integrating())

    assert journaled(world, "e2e_result") == [
        {"first_run": "not_run", "repair": "not_run", "final": "failed"}
    ]


def test_a_guard_rejection_of_the_repair_is_recorded_as_blocked() -> None:
    world, _ = isolated_world([1, 0])
    world.analyzer.findings = [(), (LEAK,)]

    world.use_case(env_files=ENV_FILES).run(world.integrating())

    assert journaled(world, "e2e_result") == [
        {"first_run": "failed", "first_exit_code": "1", "repair": "blocked", "final": "failed"}
    ]


def test_a_stack_that_did_not_come_up_has_no_e2e_result() -> None:
    world = World(stack=FakeQaStack(prepare_error=PortsBusyError((4000,))))

    world.use_case().run(world.integrating())

    assert journaled(world, "e2e_result") == []


HARNESS_ID = str(builtin_harness().id)


def test_every_answered_e2e_agent_call_journals_its_role_and_reported_usage() -> None:
    world = World(executor=FakeE2eExecutor(exit_code=1))
    world.planner.usage = AgentUsage(900, 120, 0.2)
    world.pi.usage = AgentUsage(5000, 800)

    world.use_case().run(world.integrating())

    assert journaled(world, "agent_call") == [
        {
            "role": "e2e_brief",
            "backend": "claude",
            "harness": HARNESS_ID,
            "input_tokens": "900",
            "output_tokens": "120",
            "cost_usd": "0.2",
        },
        {
            "role": "e2e_draft",
            "backend": "pi",
            "harness": HARNESS_ID,
            "input_tokens": "5000",
            "output_tokens": "800",
        },
        {
            "role": "e2e_repair",
            "backend": "pi",
            "harness": HARNESS_ID,
            "input_tokens": "5000",
            "output_tokens": "800",
        },
    ]

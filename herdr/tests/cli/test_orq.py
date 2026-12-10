"""``herdr-orq`` end to end on a synthetic parent, with scripted LLM backends."""

from __future__ import annotations

import json
import shutil
from importlib.resources import as_file, files
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from support.orchestration_fakes import (
    FakeFlowGateway,
    FakeNotifier,
    FakeRunHolders,
    ManualClock,
    ScriptedRunners,
    TickingClock,
    pr,
)
from support.planning_fakes import VALID_ANSWER, answer_json, answer_task
from support.planning_fixtures import DIGESTS, acme_manifest, flow_document
from support.sandbox import PACKAGE_COMMAND
from support.verification_fakes import (
    E2eWritingAgent,
    FakeAnalyzer,
    FakeDependencies,
    FakeE2eExecutor,
    FakeEnvFiles,
    FakeGitHost,
    FakeGitWorkspace,
    FakeInspector,
    FakeQaStack,
    open_pr,
)

from herdr_kit.adapters.flow_config_file import load_optional_flow_config
from herdr_kit.adapters.herdr_flow_gateway import HerdrFlowGateway
from herdr_kit.cli.exit_codes import (
    EXIT_AGENT,
    EXIT_HERDR,
    EXIT_INTERRUPTED,
    EXIT_LOCKED,
    EXIT_OK,
    EXIT_PLAN_INVALID,
    EXIT_RUN_FAILED,
    EXIT_TIMEOUT,
    EXIT_USAGE,
)
from herdr_kit.cli.orq import OrqDependencies, VerificationTools, main
from herdr_kit.shared.ports.agent_runner import AgentQuotaExceeded, AgentRunnerError

if TYPE_CHECKING:
    import argparse

    from herdr_kit.orchestration.application.plan_run import RunnerFactory
    from herdr_kit.orchestration.application.ports import ArmRequest, FlowStatus

BRIEF = "# Brief\n- a client marks a favorite"


def fake_verification() -> VerificationTools:
    """Verification against nothing real: every step answers like a clean run."""
    return VerificationTools(
        git=FakeGitWorkspace(),
        stack=FakeQaStack(),
        dependencies=FakeDependencies(),
        e2e=FakeE2eExecutor(),
        e2e_agent=E2eWritingAgent(),
        host=FakeGitHost(fallback=open_pr("task-head")),
        env=FakeEnvFiles(),
        inspector=FakeInspector(),
        analyzer=FakeAnalyzer(),
    )


def make_parent(tmp_path: Path) -> Path:
    parent = tmp_path / "Acme"
    herdr = parent / ".herdr"
    (herdr / "context").mkdir(parents=True)
    manifest = acme_manifest().to_document()
    (herdr / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    for name, text in DIGESTS.items():
        (herdr / "context" / f"{name}.md").write_text(text, encoding="utf-8")
    (tmp_path / "flow.json").write_text(json.dumps(flow_document()), encoding="utf-8")
    return parent


class Harness:
    def __init__(self, tmp_path: Path, runners: ScriptedRunners) -> None:
        self.parent = make_parent(tmp_path)
        self.config = str(tmp_path / "flow.json")
        self.runners = runners
        self.notifier = FakeNotifier()
        self.models: list[str] = []
        self.flows = FakeFlowGateway()
        self.ticker = ManualClock()
        self.environ = {"HERDR_WORKSPACE_ID": "w1"}
        self.tty = True
        self.answers: list[str] = []
        self.questions: list[str] = []
        self.tools = fake_verification()
        self.holders = FakeRunHolders()

    def ask(self, question: str) -> str:
        self.questions.append(question)
        return self.answers.pop(0)

    def factory(self, args: argparse.Namespace) -> RunnerFactory:
        self.models.append(args.model)
        return self.runners

    def run(self, *argv: str) -> int:
        deps = OrqDependencies(
            runners=self.factory,
            notifier=self.notifier,
            clock=TickingClock(),
            load_config=load_optional_flow_config,
            flows=lambda: self.flows,
            ticker=self.ticker,
            environ=self.environ,
            interactive=lambda: self.tty,
            ask=self.ask,
            verification=lambda _args: self.tools,
            holders=lambda _run_dir: self.holders,
        )
        return main(list(argv), deps)

    def plan(self, *extra: str) -> int:
        return self.run(
            "plan", "Agregar favoritos", "--parent", str(self.parent), "--config", self.config,
            *extra,
        )  # fmt: skip

    def run_ids(self) -> list[str]:
        return sorted(p.name for p in (self.parent / ".herdr" / "runs").iterdir())


def test_plan_persists_the_run_and_prints_a_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[VALID_ANSWER, BRIEF]))

    code = harness.plan("--ticket", "ACME-12", "--model", "sonnet")

    out = capsys.readouterr().out
    assert code == EXIT_OK
    [run_id] = harness.run_ids()
    run_dir = harness.parent / ".herdr" / "runs" / run_id
    assert {p.name for p in run_dir.iterdir()} >= {"state.json", "plan.json", "events.jsonl"}
    assert (run_dir / "tasks" / "api.md").is_file()
    assert f"run {run_id} planned by claude" in out
    assert "contract: contract.md" in out
    assert "screen  acme-fe  acme-12-screen" in out
    assert harness.models == ["sonnet"]


def test_plan_json_prints_state_and_plan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[VALID_ANSWER, BRIEF]))

    assert harness.plan("--json") == EXIT_OK

    printed = json.loads(capsys.readouterr().out)
    assert printed["run"]["phase"] == "planned"
    assert [t["id"] for t in printed["plan"]["tasks"]] == ["api", "screen"]


def test_plan_without_manifest_tells_to_run_herdr_init(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    harness = Harness(tmp_path, ScriptedRunners())

    code = harness.run("plan", "x", "--parent", str(empty), "--config", harness.config)

    assert code == EXIT_USAGE
    assert "herdr-init" in capsys.readouterr().err
    assert not (empty / ".herdr").exists()


def test_an_invalid_plan_after_repair_exits_with_its_code_and_stays_resumable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = '{"scope": "x", "tasks": []}'
    harness = Harness(tmp_path, ScriptedRunners(claude=[bad, bad]))

    code = harness.plan()

    err = capsys.readouterr().err
    assert code == EXIT_PLAN_INVALID
    [run_id] = harness.run_ids()
    assert f"herdr-orq resume {run_id}" in err


def test_a_backend_failure_exits_with_the_agent_code(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[AgentRunnerError("claude: overloaded")]))

    assert harness.plan() == EXIT_AGENT


def test_a_fallback_is_shown_and_notified(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runners = ScriptedRunners(claude=[AgentQuotaExceeded("claude: limit")], pi=[VALID_ANSWER])
    harness = Harness(tmp_path, runners)

    assert harness.plan() == EXIT_OK

    assert "planned by pi (fallback since" in capsys.readouterr().out
    assert len(harness.notifier.sent) == 1


def test_show_and_list_read_the_persisted_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[VALID_ANSWER, BRIEF]))
    harness.plan()
    [run_id] = harness.run_ids()
    capsys.readouterr()

    assert harness.run("show", run_id, "--parent", str(harness.parent)) == EXIT_OK
    shown = capsys.readouterr().out
    assert harness.run("list", "--parent", str(harness.parent)) == EXIT_OK
    listed = capsys.readouterr().out

    assert "phase: planned" in shown
    assert "api  acme-be  api" in shown
    assert run_id in listed
    assert "planned" in listed


def test_show_of_an_unknown_or_malformed_run_id_is_a_usage_error(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ScriptedRunners())
    parent = str(harness.parent)

    assert harness.run("show", "20261127-021500-nope", "--parent", parent) == EXIT_USAGE
    assert harness.run("show", "../etc", "--parent", parent) == EXIT_USAGE


def test_resume_replans_an_interrupted_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runners = ScriptedRunners(claude=[AgentRunnerError("claude: overloaded")])
    harness = Harness(tmp_path, runners)
    assert harness.plan() == EXIT_AGENT
    [run_id] = harness.run_ids()
    runners.claude.append(VALID_ANSWER)
    capsys.readouterr()

    code = harness.run(
        "resume", run_id, "--parent", str(harness.parent), "--config", harness.config
    )

    assert code == EXIT_OK
    assert f"run {run_id} planned by claude" in capsys.readouterr().out


def test_resume_of_a_planned_run_dispatches_and_verifies_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[VALID_ANSWER, BRIEF]))
    harness.flows.polls = {"acme-be@api": [pr("u1")], "acme-fe@screen": [pr("u2")]}
    host = harness.tools.host
    assert isinstance(host, FakeGitHost)
    host.heads = {"u1": open_pr("api-part2", base="api"), "u2": open_pr("screen")}
    harness.plan()
    [run_id] = harness.run_ids()
    capsys.readouterr()

    code = harness.run(
        "resume", run_id, "--parent", str(harness.parent), "--config", harness.config
    )

    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert f"run {run_id} done" in out
    assert f"report: {harness.parent / '.herdr' / 'runs' / run_id / 'report.md'}" in out
    assert harness.run("show", run_id, "--parent", str(harness.parent)) == EXIT_OK
    shown = capsys.readouterr().out
    assert "      integrated from: origin/api-part2 (stack top)" in shown
    assert "      integrated from: origin/screen\n" in shown + "\n"


# --------------------------------------------------------------------------- #
# herdr-orq run: plan, confirm, dispatch and wait (herdr-flow faked)
# --------------------------------------------------------------------------- #

THREE_TASKS = answer_json(
    answer_task("t1", "acme-be", branch_slug="api", touches=("functions/src/routes",)),
    answer_task("t2", "acme-fe", branch_slug="screen", touches=("app",)),
    answer_task("t3", "acme-be", branch_slug="cache", depends_on=("t1",), touches=("src",)),
    contract="POST /favorites -> 201",
)
T1, T2, T3 = "acme-be@acme-1-api", "acme-fe@acme-1-screen", "acme-be@acme-1-cache"


def run_task(harness: Harness, *extra: str) -> int:
    return harness.run(
        "run", "Agregar favoritos", "--ticket", "ACME-1", "--parent", str(harness.parent),
        "--config", harness.config, *extra,
    )  # fmt: skip


def run_state(harness: Harness) -> dict[str, object]:
    [run_id] = harness.run_ids()
    path = harness.parent / ".herdr" / "runs" / run_id / "state.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_run_yes_dispatches_three_tasks_with_a_stacked_base_and_verifies_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    developing = FakeFlowGateway().poll("x")  # the default answer: still developing
    harness.flows.polls = {
        T1: [developing, pr("https://gh/acme-be/pull/1")],
        T2: [pr("https://gh/acme-fe/pull/2")],
        T3: [pr("https://gh/acme-be/pull/3")],
    }
    in_flight_when_arming: list[int] = []

    def record_in_flight(_request: object) -> None:
        tasks = run_state(harness)["tasks"]
        assert isinstance(tasks, dict)
        in_flight_when_arming.append(
            sum(t["status"] in {"armed", "developing"} for t in tasks.values())  # type: ignore[index]
        )

    harness.flows.on_arm = record_in_flight

    code = run_task(harness, "--yes", "--max-parallel", "2", "--poll", "5")

    out = capsys.readouterr().out
    assert code == EXIT_OK, out
    assert [(a.key, a.base, a.agent_suffix) for a in harness.flows.armed] == [
        (T1, "main", "1t1"),
        (T2, "main", "1t2"),
        (T3, "acme-1-api", "1t3"),
    ]
    assert all(a.task_file.endswith(f"/tasks/{a.agent_suffix[1:]}.md") for a in harness.flows.armed)
    assert max(in_flight_when_arming) <= 2
    assert harness.ticker.sleeps == [5.0, 5.0, 5.0]
    assert harness.questions == []
    state = run_state(harness)
    assert state["phase"] == "done"
    assert "status: pr_open  suffix: 1t3  base: acme-1-api  pr: https://gh/acme-be/pull/3" in out
    assert "every task has an open PR; verifying" in out


def test_run_prints_each_journal_event_on_stderr_and_keeps_stdout_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    harness.flows.polls = {
        T1: [pr("https://gh/acme-be/pull/1")],
        T2: [pr("https://gh/acme-fe/pull/2")],
        T3: [pr("https://gh/acme-be/pull/3")],
    }

    assert run_task(harness, "--yes", "--poll", "5") == EXIT_OK

    captured = capsys.readouterr()
    assert "] phase planning -> planned" in captured.err
    assert "] planner answered (claude " in captured.err
    assert "] t1: pending -> armed" in captured.err
    assert "] verification passed: " in captured.err
    assert "herdr-orq [" not in captured.out
    [run_id] = harness.run_ids()
    events = harness.parent / ".herdr" / "runs" / run_id / "events.jsonl"
    journaled = len(events.read_text(encoding="utf-8").splitlines())
    assert captured.err.count("herdr-orq [") == journaled


def test_read_only_commands_print_no_progress(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS]))
    assert harness.run("plan", "Agregar favoritos", "--parent", str(harness.parent)) == EXIT_OK
    capsys.readouterr()
    [run_id] = harness.run_ids()

    assert harness.run("show", run_id, "--parent", str(harness.parent)) == EXIT_OK
    assert harness.run("report", run_id, "--parent", str(harness.parent)) == EXIT_OK

    assert "herdr-orq [" not in capsys.readouterr().err


def test_run_takes_max_parallel_from_flow_json(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    config = json.loads((tmp_path / "flow.json").read_text(encoding="utf-8"))
    config["defaults"] = {"max_parallel": 1}
    (tmp_path / "flow.json").write_text(json.dumps(config), encoding="utf-8")
    harness.flows.polls = {T1: [pr("u1")], T2: [pr("u2")], T3: [pr("u3")]}

    assert run_task(harness, "--yes") == EXIT_OK

    assert [a.key for a in harness.flows.armed] == [T1, T2, T3]
    assert len(harness.ticker.sleeps) == 3  # one task per tick


def test_run_without_a_terminal_needs_yes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    harness.tty = False

    assert run_task(harness) == EXIT_USAGE

    assert "pass --yes" in capsys.readouterr().err
    assert not (harness.parent / ".herdr" / "runs").exists()


def test_run_outside_herdr_is_refused_before_planning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    harness.environ = {}

    assert run_task(harness, "--yes") == EXIT_USAGE

    assert "HERDR_WORKSPACE_ID is not set" in capsys.readouterr().err
    assert harness.runners.primary.requests == []


def test_run_asks_on_a_terminal_and_a_no_keeps_the_run_planned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    harness.answers = ["n"]

    assert run_task(harness) == EXIT_OK

    assert harness.questions == ["Dispatch 3 task(s) to herdr-flow? [y/N] "]
    assert harness.flows.armed == []
    assert run_state(harness)["phase"] == "planned"
    assert "herdr-orq resume" in capsys.readouterr().out


def test_a_capped_task_fails_the_run_with_its_code(tmp_path: Path) -> None:
    from support.orchestration_fakes import CAPPED  # noqa: PLC0415

    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    harness.flows.polls = {T1: [CAPPED], T2: [pr("u2")]}

    assert run_task(harness, "--yes") == EXIT_RUN_FAILED

    state = run_state(harness)
    assert state["phase"] == "failed"
    assert state["tasks"]["t3"]["status"] == "blocked"  # type: ignore[index]


def test_a_dispatch_timeout_exits_resumable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))

    assert run_task(harness, "--yes", "--timeout", "60") == EXIT_TIMEOUT

    [run_id] = harness.run_ids()
    assert f"herdr-orq resume {run_id}" in capsys.readouterr().err
    assert run_state(harness)["phase"] == "dispatching"


def test_ctrl_c_exits_with_the_interrupt_code(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    harness.ticker.interrupt_after = 1

    assert run_task(harness, "--yes") == EXIT_INTERRUPTED

    assert run_state(harness)["tasks"]["t1"]["status"] == "developing"  # type: ignore[index]


@pytest.mark.parametrize(("extra", "trusted"), [((), False), (("--trust-repository",), True)])
def test_repository_trust_is_opt_in_for_registered_repos(
    tmp_path: Path, extra: tuple[str, ...], trusted: bool
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    harness.flows.polls = {T1: [pr("u1")], T2: [pr("u2")], T3: [pr("u3")]}

    run_task(harness, "--yes", *extra)

    assert [a.trust_repository for a in harness.flows.armed] == [trusted] * 3


# --------------------------------------------------------------------------- #
# the acme-be false cap: a drain to the final round is not a cap; a failed run
# whose capped task got a PR after a human decision is recovered with `resume`
# --------------------------------------------------------------------------- #

PR_T1 = "https://github.com/acme/acme-be/pull/422"


class RealPollGateway:
    """Arms like the fake; polls through the packaged ``herdr-flow wait`` over flow
    state files, which ``steps`` rewrite before each poll of a key (one per poll)."""

    def __init__(self, harness: Harness, state_dir: Path) -> None:
        self.arms = FakeFlowGateway()
        command = (*PACKAGE_COMMAND, "--config", harness.config, "--state-dir", str(state_dir))
        self.real = HerdrFlowGateway(command)
        self.state_dir = state_dir
        self.steps: dict[str, list[dict[str, str | None]]] = {}
        self.answers: list[tuple[str, str]] = []

    def arm(self, request: ArmRequest) -> None:
        self.arms.arm(request)

    def poll(self, key: str) -> FlowStatus:
        steps = self.steps.get(key, [])
        if steps:
            files = steps.pop(0) if len(steps) > 1 else steps[0]
            flow = self.state_dir / key
            for name, text in files.items():
                path = flow / name
                if text is None:
                    path.unlink(missing_ok=True)
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
        status = self.real.poll(key)
        self.answers.append((key, status.state.value))
        return status


def drain_to_the_final_round_in_flight() -> dict[str, str | None]:
    """The real state while `drain` prompted round 2/2: reviewed 1, 6 findings waiting."""
    files: dict[str, str | None] = {
        "round": "2\n",
        "reviewed_round": "1\n",
        "processed_hash": "1422548ebab9c7d7\n",
        "verdicts/qa.1422548ebab9c7d7": "fail\n",
        "verdicts/review.1422548ebab9c7d7": "fail\n",
    }
    files.update({f"inbox/review-{i}.md": "finding\n" for i in range(6)})
    return files


def final_round_passed_and_delivered() -> dict[str, str | None]:
    files: dict[str, str | None] = {
        "reviewed_round": "2\n",
        "processed_hash": "ad82d5d8350d161e\n",
        "verdicts/qa.ad82d5d8350d161e": "pass\n",
        "verdicts/review.ad82d5d8350d161e": "pass\n",
        "pr_url": PR_T1 + "\n",
    }
    files.update({f"inbox/review-{i}.md": None for i in range(6)})
    return files


def test_a_poll_during_the_drain_to_the_final_round_is_not_a_cap(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    config = json.loads(Path(harness.config).read_text(encoding="utf-8"))
    config["defaults"] = {"max_rounds": 2}
    Path(harness.config).write_text(json.dumps(config), encoding="utf-8")
    gateway = RealPollGateway(harness, tmp_path / "flow-state")
    gateway.steps = {
        T1: [drain_to_the_final_round_in_flight(), final_round_passed_and_delivered()],
        T2: [{"pr_url": "https://github.com/acme/acme-fe/pull/2\n"}],
        T3: [{"pr_url": "https://github.com/acme/acme-be/pull/423\n"}],
    }
    harness.flows = gateway  # type: ignore[assignment]

    code = run_task(harness, "--yes", "--poll", "5")

    assert code == EXIT_OK
    assert gateway.answers[0] == (T1, "developing")  # not capped while the drain runs
    state = run_state(harness)
    assert state["phase"] == "done"
    t1 = state["tasks"]["t1"]  # type: ignore[index]
    assert (t1["status"], t1["pr_url"]) == ("pr_open", PR_T1)  # type: ignore[index]
    assert not any("capped" in title for title, _body in harness.notifier.sent)


def test_resume_of_a_failed_run_whose_capped_task_now_has_a_pr_verifies_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from support.orchestration_fakes import CAPPED  # noqa: PLC0415

    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    harness.flows.polls = {T1: [CAPPED], T2: [pr("u2")]}
    assert run_task(harness, "--yes") == EXIT_RUN_FAILED
    [run_id] = harness.run_ids()
    where = ("--parent", str(harness.parent), "--config", harness.config)
    capsys.readouterr()

    assert harness.run("show", run_id, "--parent", str(harness.parent)) == EXIT_OK
    assert f"herdr-orq resume {run_id}" in capsys.readouterr().out

    # Nothing decided yet: the re-check leaves the run failed, with the same error.
    error = run_state(harness)["error"]
    assert harness.run("resume", run_id, *where) == EXIT_RUN_FAILED
    assert "nothing changed" in capsys.readouterr().out
    assert (run_state(harness)["phase"], run_state(harness)["error"]) == ("failed", error)

    # A human finished the capped flow by hand and it delivered its PR.
    harness.flows.polls[T1] = [pr(PR_T1)]
    harness.flows.polls[T3] = [pr("u3")]

    code = harness.run("resume", run_id, *where)

    assert code == EXIT_OK, capsys.readouterr()
    state = run_state(harness)
    assert state["phase"] == "done"
    assert state["error"] is None
    assert {t: r["status"] for t, r in state["tasks"].items()} == dict.fromkeys(  # type: ignore[union-attr]
        ("t1", "t2", "t3"), "pr_open"
    )
    assert state["tasks"]["t1"]["pr_url"] == PR_T1  # type: ignore[index]
    assert harness.flows.armed[-1].key == T3
    events = (harness.parent / ".herdr" / "runs" / run_id / "events.jsonl").read_text()
    assert '"kind": "repoll"' in events
    assert '"to": "waiting"' in events


def stopped_run(harness: Harness) -> str:
    """A run left dispatching with t1 and t2 developing (the wait timed out)."""
    assert run_task(harness, "--yes", "--timeout", "60") == EXIT_TIMEOUT
    [run_id] = harness.run_ids()
    return run_id


def down(harness: Harness, run_id: str, *extra: str) -> int:
    return harness.run("down", run_id, "--parent", str(harness.parent), *extra)


def test_run_holds_its_run_while_it_works_and_releases_it(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))

    run_id = stopped_run(harness)

    assert harness.holders.claimed == [run_id]
    assert harness.holders.released == [run_id]


def test_resume_of_a_run_another_herdr_orq_holds_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    run_id = stopped_run(harness)
    harness.holders.pids[run_id] = 4242

    code = harness.run(
        "resume", run_id, "--parent", str(harness.parent), "--config", harness.config
    )

    assert code == EXIT_LOCKED
    assert "4242" in capsys.readouterr().err


def test_down_closes_the_flows_keeping_them_resumable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    run_id = stopped_run(harness)
    capsys.readouterr()

    assert down(harness, run_id) == EXIT_OK

    assert harness.flows.downed == [(T1, True), (T2, True)]
    assert run_state(harness)["tasks"]["t1"]["status"] == "armed"  # type: ignore[index]
    assert f"herdr-orq resume {run_id}" in capsys.readouterr().out


def test_down_interrupts_the_live_herdr_orq_first(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    run_id = stopped_run(harness)
    harness.holders.pids[run_id] = 4242

    assert down(harness, run_id, "--wait", "5") == EXIT_OK

    assert harness.holders.interrupted == [4242]
    assert harness.holders.waited == [(4242, 5.0)]
    assert "4242" in capsys.readouterr().out


def test_down_of_a_holder_that_will_not_stop_closes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    run_id = stopped_run(harness)
    harness.holders.pids[run_id] = 4242
    harness.holders.stubborn.add(4242)

    assert down(harness, run_id) == EXIT_TIMEOUT

    assert harness.flows.downed == []
    assert "kill -TERM 4242" in capsys.readouterr().err


def test_down_cancel_resets_the_flows_and_cancels_the_run(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    run_id = stopped_run(harness)

    assert down(harness, run_id, "--cancel") == EXIT_OK

    assert harness.flows.downed == [(T1, False), (T2, False)]
    assert run_state(harness)["phase"] == "cancelled"


def test_down_dry_run_prints_the_plan_and_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    run_id = stopped_run(harness)
    before = run_state(harness)
    capsys.readouterr()

    assert down(harness, run_id, "--dry-run") == EXIT_OK

    plan = json.loads(capsys.readouterr().out)
    assert plan == {
        "run_id": run_id,
        "phase": "dispatching",
        "holder": None,
        "would_close": [T1, T2],
        "keep_state": True,
        "would_cancel": False,
    }
    assert harness.flows.downed == []
    assert run_state(harness) == before


def test_a_flow_that_fails_to_close_exits_with_the_herdr_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from herdr_kit.orchestration.application.ports import FlowGatewayError  # noqa: PLC0415

    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    run_id = stopped_run(harness)
    harness.flows.down_errors[T1] = FlowGatewayError("herdr is not running")

    assert down(harness, run_id) == EXIT_HERDR

    assert "herdr is not running" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["resume", "verify"])
def test_an_unknown_run_is_a_clean_usage_error_and_claims_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    harness = Harness(tmp_path, ScriptedRunners())
    args = (command, "20260101-120000-abcd", "--parent", str(harness.parent))

    assert harness.run(*args, "--config", harness.config) == EXIT_USAGE

    assert "no run 20260101-120000-abcd" in capsys.readouterr().err
    assert harness.holders.claimed == []


@pytest.mark.parametrize("wait", ["nan", "-1", "inf"])
def test_down_refuses_a_wait_that_is_not_a_finite_positive_number(
    tmp_path: Path, wait: str
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    run_id = stopped_run(harness)

    with pytest.raises(SystemExit) as exit_info:
        down(harness, run_id, "--wait", wait)

    assert exit_info.value.code == 2
    assert harness.flows.downed == []


def test_down_of_a_finished_run_does_not_suggest_resume(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[THREE_TASKS, BRIEF]))
    run_id = stopped_run(harness)
    assert down(harness, run_id, "--cancel") == EXIT_OK
    capsys.readouterr()

    assert down(harness, run_id) == EXIT_OK

    out = capsys.readouterr().out
    assert "resume" not in out
    assert f"run {run_id} stopped (cancelled)" in out


def custom_harness(tmp_path: Path, version: str) -> Path:
    """A copy of the bundled harness under another version."""
    with as_file(files("herdr_kit.harness").joinpath("builtin")) as builtin:
        target = tmp_path / f"harness-v{version}"
        shutil.copytree(builtin, target)
    manifest = target / "harness.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace('version = "1"', f'version = "{version}"'),
        encoding="utf-8",
    )
    return target


def journaled_harnesses(harness: Harness) -> list[str]:
    journal = harness.parent / ".herdr" / "runs" / harness.run_ids()[0] / "events.jsonl"
    entries = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    return [e["detail"].get("harness", "-") for e in entries if e["kind"] == "agent_call"]


def test_plan_journals_the_bundled_harness_by_default(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[VALID_ANSWER, BRIEF]))

    assert harness.plan() == EXIT_OK

    assert [h.split("+")[0] for h in journaled_harnesses(harness)] == ["herdr@1"]


def test_plan_uses_the_harness_dir_given_by_option_over_the_environment(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[VALID_ANSWER, BRIEF]))
    harness.environ["HERDR_HARNESS"] = str(custom_harness(tmp_path, "2"))

    assert harness.plan("--harness", str(custom_harness(tmp_path, "3"))) == EXIT_OK

    assert [h.split("+")[0] for h in journaled_harnesses(harness)] == ["herdr@3"]


def test_plan_uses_the_harness_dir_from_the_environment(tmp_path: Path) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[VALID_ANSWER, BRIEF]))
    harness.environ["HERDR_HARNESS"] = str(custom_harness(tmp_path, "2"))

    assert harness.plan() == EXIT_OK

    assert [h.split("+")[0] for h in journaled_harnesses(harness)] == ["herdr@2"]


def test_plan_with_an_unreadable_harness_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path, ScriptedRunners(claude=[VALID_ANSWER, BRIEF]))

    assert harness.plan("--harness", str(tmp_path / "nope")) == EXIT_USAGE

    assert "harness.toml" in capsys.readouterr().err
    assert not (harness.parent / ".herdr" / "runs").exists()

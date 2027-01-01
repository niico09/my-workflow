"""``herdr-orq``: plan an owner's task into a persisted, resumable run, and run it.

* ``plan "<task>" [--parent PATH] [--ticket KEY-123] [--explore] [--json]``: create a
  run under ``PATH/.herdr/runs/<run-id>/`` and plan it with Claude (``pi`` takes over
  for the rest of the run once Claude reports a quota or rate limit).
* ``run "<task>" [...plan options] [--yes] [--max-parallel N] [--poll S] [--timeout S]
  [--trust-repository] [...verification options]``: plan, show the plan, confirm
  (``--yes`` skips; required without a terminal), arm one herdr-flow flow per task,
  wait until every task has an open PR, then verify: integration worktrees, QA stack,
  one E2E test, ``report.md``.
* ``verify <run-id> [...verification options]``: verify an integrating run, or verify a
  finished one again (every task must have an open PR).
* ``show <run-id>``, ``list``: read persisted runs (``show`` lists each task's status,
  branch, agent suffix and PR).
* ``report [run-id | --all | --last N] [--json]``: read-only durations, task outcomes,
  fallbacks and verification attempts of one run, or rates and means across several
  (see :mod:`herdr_kit.cli.orq_report`).
* ``failures [--harness ID] [--json]``: read-only planning failures, failed first
  reviews, capped tasks and failed verifications of every run, grouped by the harness
  id of its agent calls (see :mod:`herdr_kit.cli.orq_failures`).
* ``gate --baseline ID --candidate ID [--min-runs N] [--json]``: read-only; compares two
  harness ids' failure rates and exits 0 only when the candidate improves one and
  regresses none (see :mod:`herdr_kit.cli.orq_gate`).
* ``resume <run-id>``: continue a run from its phase (re-plan, dispatch and wait,
  verify). On a run that failed because tasks were capped or failed, it re-checks those
  flows once (after a human decided on them) and goes on when one moved.

Verification options: ``--keep-integ`` (keep the worktrees), ``--comment-prs`` (post a
short summary on each PR; off by default), ``--qa-client NAME``, ``--stack-timeout S``,
``--e2e-timeout S``, ``--e2e-agent-timeout S``.

Requires ``PATH/.herdr/manifest.json`` (``herdr-init``); never runs herdr-init itself.
Dispatching needs ``HERDR_WORKSPACE_ID`` (run it from a herdr pane): each flow opens
its worktree as a tab of that workspace. ``max_parallel`` defaults to flow.json's
``defaults.max_parallel`` (3 when absent).
Exit codes: 0 done, 1 usage/config error, 7 dispatch timeout, 9 plan invalid after the
repair round, 10 LLM backend failure, 11 a task was capped or failed, 13 verification
failed (conflict, stack, E2E), 14-15 ``gate``, 16 ``propose`` had nothing to propose,
130 interrupted. Every run stays resumable; a run that failed on capped or failed tasks
is re-checked by ``resume``, and a run whose verification failed can be verified again.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Protocol

from herdr_kit.adapters.bwrap_sandbox import sandboxed_pi
from herdr_kit.adapters.claude_cli_runner import DEFAULT_MODEL, ClaudeCliRunner
from herdr_kit.adapters.client_up_stack import ClientUpStack
from herdr_kit.adapters.flow_config_file import DEFAULT_CONFIG_PATH, load_optional_flow_config
from herdr_kit.adapters.fs_env_files import FilesystemEnvFiles
from herdr_kit.adapters.fs_evidence import FilesystemEvidence
from herdr_kit.adapters.fs_harness import load_selected_harness
from herdr_kit.adapters.fs_run_store import (
    CONTRACT_FILE,
    EVIDENCE_DIR,
    REPORT_FILE,
    FilesystemRunStore,
)
from herdr_kit.adapters.fs_workspace import FilesystemWorkspaceStore
from herdr_kit.adapters.gh_host import GhCliHost
from herdr_kit.adapters.git_workspace import GitCliWorkspace
from herdr_kit.adapters.git_worktree_guard import GitWorktreeInspector
from herdr_kit.adapters.herdr_cli import HerdrCli
from herdr_kit.adapters.herdr_flow_gateway import HerdrFlowGateway, locate_herdr_flow
from herdr_kit.adapters.langgraph_planner import (
    LangGraphPlanner,
    LangGraphUnavailableError,
    default_checkpoint_db_path,
    list_plan_threads,
    prune_plan_threads,
    stable_thread_id,
)
from herdr_kit.adapters.node_test_analyzer import NodeE2eTestAnalyzer
from herdr_kit.adapters.node_tools import NodeDependencies, NodeE2eExecutor
from herdr_kit.adapters.pi_cli_runner import PiCliRunner
from herdr_kit.adapters.pid_run_holders import PidFileRunHolders, RunHeldError
from herdr_kit.adapters.system_clock import SystemClock
from herdr_kit.cli.exit_codes import (
    EXIT_AGENT,
    EXIT_HERDR,
    EXIT_INTERRUPTED,
    EXIT_LOCKED,
    EXIT_NOTHING_TO_PROPOSE,
    EXIT_OK,
    EXIT_PLAN_INVALID,
    EXIT_RUN_FAILED,
    EXIT_TIMEOUT,
    EXIT_USAGE,
    EXIT_VERIFY_FAILED,
)
from herdr_kit.cli.orq_drain_patterns import (
    add_drain_patterns_parser,
    run_drain_patterns,
)
from herdr_kit.cli.orq_eval_dataset import add_eval_dataset_parser, run_eval_dataset
from herdr_kit.cli.orq_evals import (
    add_eval_ab_parser,
    add_eval_parser,
    add_label_parser,
    run_eval,
    run_eval_ab,
    run_label,
)
from herdr_kit.cli.orq_failures import add_failures_parser, run_failures
from herdr_kit.cli.orq_gate import add_gate_parser, run_gate
from herdr_kit.cli.orq_progress import PROGRESS_COMMANDS, stderr_progress
from herdr_kit.cli.orq_propose import add_propose_parser, run_propose
from herdr_kit.cli.orq_report import add_report_parser, run_report
from herdr_kit.cli.orq_trace_evals import add_eval_traces_parser, run_eval_traces
from herdr_kit.cli.orq_traces import add_traces_parser, run_traces
from herdr_kit.flow.domain.config import DEFAULT_MAX_PARALLEL
from herdr_kit.flow.domain.errors import FlowError
from herdr_kit.harness.domain.harness import Harness, HarnessError
from herdr_kit.orchestration.application.dispatch_run import (
    DEFAULT_POLL_S,
    DispatchRun,
    DispatchSettings,
    DispatchTimeoutError,
)
from herdr_kit.orchestration.application.plan_run import PlanRun, RunPlanningError
from herdr_kit.orchestration.application.ports import (
    FlowGatewayError,
    RunExistsError,
    RunHolders,
    RunNotFoundError,
)
from herdr_kit.orchestration.application.propose_harness import NothingToProposeError
from herdr_kit.orchestration.application.resume import (
    NothingToResumeError,
    ResumeRun,
    default_handlers,
)
from herdr_kit.orchestration.application.stop_run import HolderStillRunningError, StopRun
from herdr_kit.orchestration.domain.run import (
    IllegalTransition,
    RunId,
    RunPhase,
    RunStateFormatError,
)
from herdr_kit.orchestration.domain.schedule import TaskStatus
from herdr_kit.planning.application.plan_task import (
    Planner,
    PlanningError,
    PlanRejectedError,
    PlanTask,
)
from herdr_kit.planning.application.ports import DocumentUnreadableError
from herdr_kit.planning.domain.plan import PlanFormatError
from herdr_kit.planning.domain.targets import targets_from
from herdr_kit.planning.domain.validation import topological_order
from herdr_kit.shared.agent_fallback import FallbackRunner
from herdr_kit.shared.ports.agent_runner import AgentRunnerError
from herdr_kit.verification.application.e2e import RunE2e
from herdr_kit.verification.application.guard import GuardE2eTest
from herdr_kit.verification.application.integrate import IntegrateRun
from herdr_kit.verification.application.stack import RunStack
from herdr_kit.verification.application.verify_run import (
    VerificationSteps,
    VerifyRun,
    VerifySettings,
)
from herdr_kit.verification.domain.e2e import TESTS_DIR
from herdr_kit.verification.domain.integration import DevRepo
from herdr_kit.verification.domain.stack import QaTarget
from herdr_kit.workspace.domain.classification import RepoKind
from herdr_kit.workspace.domain.manifest import ManifestFormatError
from herdr_kit.workspace.domain.registration import side_of

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from herdr_kit.flow.domain.config import FlowConfig
    from herdr_kit.flow.domain.copy_files import EnvCopy
    from herdr_kit.orchestration.application.plan_run import RunnerFactory
    from herdr_kit.orchestration.application.ports import FlowGateway
    from herdr_kit.orchestration.domain.journal import JournalEntry
    from herdr_kit.orchestration.domain.run import RunState
    from herdr_kit.planning.domain.plan import Plan
    from herdr_kit.shared.agent_fallback import BackendSwitch
    from herdr_kit.shared.ports.agent_runner import AgentRunner
    from herdr_kit.shared.ports.clock import Clock, WallClock
    from herdr_kit.shared.ports.herdr import Notifier
    from herdr_kit.verification.application.ports import (
        DependencyInstaller,
        E2eExecutor,
        E2eTestAnalyzer,
        EnvFiles,
        GitHost,
        GitWorkspace,
        QaStack,
        WorktreeInspector,
    )
    from herdr_kit.workspace.domain.qa import QaHarness

PROG = "herdr-orq"
WORKSPACE_ENV = "HERDR_WORKSPACE_ID"
QA_CONTRACT = "agents/qa-tester.md"
DEFAULT_STACK_TIMEOUT_S = 900.0
DEFAULT_E2E_TIMEOUT_S = 1800.0
DEFAULT_E2E_AGENT_TIMEOUT_S = 2700.0
DEFAULT_DOWN_WAIT_S = 60.0
HOLDING_COMMANDS = frozenset({"run", "resume", "verify"})
RESUMABLE_AFTER_DOWN = frozenset(RunPhase) - {RunPhase.DONE, RunPhase.CANCELLED}
"""Commands that work on a run, and so record themselves as its holder."""
_UNREADABLE = (RunStateFormatError, PlanFormatError, ValueError)
_USAGE_ERRORS = (
    DocumentUnreadableError,
    HarnessError,
    IllegalTransition,
    PlanningError,
    FlowError,
    ManifestFormatError,
    RunExistsError,
    FlowGatewayError,
    RunNotFoundError,
    NothingToResumeError,
    *_UNREADABLE,
)


@dataclass(frozen=True, slots=True)
class OrqDependencies:
    """What ``main`` wires into the use cases; tests pass fakes for the LLM and herdr."""

    runners: Callable[[argparse.Namespace], RunnerFactory]
    notifier: Notifier
    clock: WallClock
    load_config: Callable[[str], FlowConfig | None]
    flows: Callable[[], FlowGateway]
    """Built only when a run is dispatched."""
    ticker: Clock
    """Monotonic time and sleeping between dispatch ticks."""
    environ: Mapping[str, str]
    interactive: Callable[[], bool]
    """Whether a human can answer the confirmation."""
    ask: Callable[[str], str]
    verification: Callable[[argparse.Namespace], VerificationTools]
    """Built only when a run is verified."""
    holders: Callable[[Callable[[RunId], Path]], HeldRuns]
    """Which herdr-orq works on each run, given where a run's folder is."""


class HeldRuns(RunHolders, Protocol):
    """The run holders, plus the claim and release of the process that works on a run."""

    def claim(self, run_id: RunId) -> None:
        """Raises :class:`RunHeldError` when another live process holds the run."""
        ...

    def release(self, run_id: RunId) -> None: ...


@dataclass(frozen=True, slots=True)
class VerificationTools:
    """The outside world a verification touches."""

    git: GitWorkspace
    stack: QaStack
    dependencies: DependencyInstaller
    e2e: E2eExecutor
    e2e_agent: AgentRunner
    """The E2E executor agent (full tools): pi, inside a bubblewrap sandbox."""
    host: GitHost
    env: EnvFiles
    """Copies the parent's allowlisted env files in for the stack, and out again."""
    inspector: WorktreeInspector
    """What the E2E agent changed in the front's integration worktree (the guard)."""
    analyzer: E2eTestAnalyzer
    """Static analysis of the agent's test before it runs on the host (the guard)."""


def production_verification(args: argparse.Namespace) -> VerificationTools:
    return VerificationTools(
        git=GitCliWorkspace(),
        stack=ClientUpStack(),
        dependencies=NodeDependencies(),
        e2e=NodeE2eExecutor(),
        e2e_agent=sandboxed_pi(
            model=args.pi_model, timeout_s=args.e2e_agent_timeout, writable=(TESTS_DIR,)
        ),
        host=GhCliHost(),
        env=FilesystemEnvFiles(),
        inspector=GitWorktreeInspector(),
        analyzer=NodeE2eTestAnalyzer(),
    )


def claude_with_pi_fallback(args: argparse.Namespace) -> RunnerFactory:
    """Claude first; pi for the rest of the run once Claude hits a quota."""

    def build(on_switch: Callable[[BackendSwitch], None], *, fallback_active: bool) -> AgentRunner:
        return FallbackRunner(
            ClaudeCliRunner(model=args.model),
            PiCliRunner(model=args.pi_model),
            on_switch=on_switch,
            switched=fallback_active,
        )

    return build


def herdr_flow_gateway() -> FlowGateway:
    """herdr-flow from the same installation as this herdr-orq, else from PATH."""
    command = locate_herdr_flow(
        entry_point=sys.argv[0], path=os.environ.get("PATH"), interpreter=sys.executable
    )
    return HerdrFlowGateway(command)


def production_dependencies() -> OrqDependencies:
    clock = SystemClock()
    return OrqDependencies(
        runners=claude_with_pi_fallback,
        notifier=HerdrCli(),
        clock=clock,
        load_config=load_optional_flow_config,
        flows=herdr_flow_gateway,
        ticker=clock,
        environ=os.environ,
        interactive=sys.stdin.isatty,
        ask=input,
        verification=production_verification,
        holders=PidFileRunHolders,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG, description="Plan an owner's task into a resumable multi-repo run."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    plan = commands.add_parser("plan", help="create a run and plan it")
    _task_options(plan)
    _planning_options(plan)

    run = commands.add_parser("run", help="plan, confirm, dispatch and wait for the PRs")
    _task_options(run)
    _planning_options(run)
    run.add_argument("--yes", action="store_true", help="dispatch without asking")
    _dispatch_options(run)
    _verification_options(run)

    verify = commands.add_parser(
        "verify", help="integrate and verify a run whose tasks all have open PRs"
    )
    verify.add_argument("run_id")
    _planning_options(verify)
    _verification_options(verify)

    show = commands.add_parser("show", help="print a run's state and plan")
    show.add_argument("run_id")
    _parent_option(show)
    show.add_argument("--json", action="store_true", help="print one JSON object")

    add_report_parser(commands)
    add_failures_parser(commands)
    add_drain_patterns_parser(commands)
    add_gate_parser(commands)
    add_propose_parser(commands)
    add_traces_parser(commands)
    add_label_parser(commands)
    add_eval_parser(commands)
    add_eval_ab_parser(commands)
    add_eval_dataset_parser(commands)
    add_eval_traces_parser(commands)

    plan_threads = commands.add_parser(
        "plan-threads",
        help="list or prune persisted LangGraph plan checkpoint threads in SQLite",
    )
    plan_threads.add_argument(
        "--checkpoint-db",
        default=None,
        help="SQLite path (default $XDG_STATE_HOME/herdr/plan-checkpoints.sqlite)",
    )
    plan_threads.add_argument("--prune", action="store_true", help="delete stored threads")
    plan_threads.add_argument("--thread-id", default=None, help="prune only this thread id")
    plan_threads.add_argument(
        "--keep",
        type=int,
        default=None,
        help="when pruning without --thread-id, keep the N most recent threads",
    )
    plan_threads.add_argument("--json", action="store_true", help="print JSON output")
    plan_threads.set_defaults(parent=".")

    listing = commands.add_parser("list", help="list the parent's runs, oldest first")
    _parent_option(listing)

    down = commands.add_parser(
        "down", help="stop a run: its herdr-orq and its flows (resumable unless --cancel)"
    )
    down.add_argument("run_id")
    _parent_option(down)
    down.add_argument(
        "--cancel",
        action="store_true",
        help="reset the flows and end the run as cancelled (no resume)",
    )
    down.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    down.add_argument(
        "--wait",
        type=_positive_seconds,
        default=DEFAULT_DOWN_WAIT_S,
        help=f"seconds to wait for the run's herdr-orq to exit (default {DEFAULT_DOWN_WAIT_S:g})",
    )

    resume = commands.add_parser("resume", help="continue a run from its phase")
    resume.add_argument("run_id")
    _planning_options(resume)
    _dispatch_options(resume)
    _verification_options(resume)
    return parser


def _positive_seconds(text: str) -> float:
    """A finite number of seconds above zero (``nan`` would wait forever)."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number of seconds: {text!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"seconds must be a finite number above 0: {text!r}")
    return value


def _verification_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--keep-integ", action="store_true", help="keep the integration and QA worktrees"
    )
    parser.add_argument(
        "--comment-prs",
        action="store_true",
        help="post a short verification summary on each PR (off by default)",
    )
    parser.add_argument("--qa-client", help="QA harness client manifest (default: the only one)")
    for flag, default, what in (
        ("--stack-timeout", DEFAULT_STACK_TIMEOUT_S, "for the QA stack to be ready"),
        ("--e2e-timeout", DEFAULT_E2E_TIMEOUT_S, "for the E2E run herdr-orq starts"),
        ("--e2e-agent-timeout", DEFAULT_E2E_AGENT_TIMEOUT_S, "for the E2E agent (pi)"),
    ):
        parser.add_argument(
            flag, type=float, default=default, help=f"seconds to wait {what} (default {default:g})"
        )


def _task_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("task", help="the owner's task, in any language")
    parser.add_argument("--ticket", help="ticket key (e.g. ACME-123): prefixes every branch")
    parser.add_argument(
        "--explore",
        action="store_true",
        help="let the planner read the parent read-only (Claude only; secrets denied)",
    )


def _dispatch_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--max-parallel",
        type=int,
        help=f"flows at once (default: flow.json defaults.max_parallel, else "
        f"{DEFAULT_MAX_PARALLEL})",
    )
    parser.add_argument(
        "--poll",
        type=float,
        default=DEFAULT_POLL_S,
        help=f"seconds between checks (default {DEFAULT_POLL_S:g})",
    )
    parser.add_argument("--timeout", type=float, help="stop waiting after SECONDS (resumable)")
    parser.add_argument(
        "--trust-repository",
        action="store_true",
        help="arm flows of repos registered in flow.json with herdr's Git trust (herdr "
        "remembers it for the repository; only for repositories you have verified)",
    )


def _parent_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--parent", default=".", help="parent directory (default: .)")


def _planning_options(parser: argparse.ArgumentParser) -> None:
    _parent_option(parser)
    parser.add_argument(
        "--model", default=DEFAULT_MODEL, help=f"Claude model (default {DEFAULT_MODEL})"
    )
    parser.add_argument("--pi-model", help="pi model pattern for the fallback (default: pi's)")
    parser.add_argument(
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help=f"herdr-flow config (default {DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    parser.add_argument(
        "--harness",
        metavar="DIR",
        help="harness directory (harness.toml + templates); default: $HERDR_HARNESS, "
        "else the bundled one",
    )
    parser.add_argument(
        "--engine",
        choices=("default", "langgraph"),
        default="default",
        help="planning engine (default: default; opt-in prototype: langgraph)",
    )
    parser.add_argument(
        "--checkpoint-db",
        default=None,
        help=(
            "SQLite path for LangGraph plan checkpoints "
            "(default $XDG_STATE_HOME/herdr/plan-checkpoints.sqlite)"
        ),
    )
    parser.add_argument(
        "--thread-id",
        default=None,
        help=(
            "LangGraph checkpoint thread id (default: derived stably from parent, ticket and task)"
        ),
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="resume an interrupted LangGraph plan from its latest SQLite checkpoint",
    )


def main(argv: list[str] | None = None, deps: OrqDependencies | None = None) -> int:
    args = build_parser().parse_args(argv)
    parent = Path(args.parent).expanduser().resolve()
    if not parent.is_dir():
        return _fail(f"not a directory: {parent}")
    deps = deps or production_dependencies()
    holders = deps.holders(FilesystemRunStore(parent).run_dir)
    claims = _Claims(holders)
    holding = args.command in HOLDING_COMMANDS
    store = FilesystemRunStore(
        parent,
        on_create=claims.claim if holding else None,
        on_event=stderr_progress() if args.command in PROGRESS_COMMANDS else None,
    )
    try:
        return _execute(_Command(args, parent, store, deps, holders), claims)
    finally:
        claims.release_all()


class _Claims:
    """The runs this process works on, held (``orq.pid``) until it ends, so
    ``herdr-orq down`` can find and interrupt it."""

    def __init__(self, holders: HeldRuns) -> None:
        self._holders = holders
        self._claimed: list[RunId] = []

    def claim(self, run_id: RunId) -> None:
        """Raises :class:`RunHeldError` when another live herdr-orq holds the run."""
        self._holders.claim(run_id)
        self._claimed.append(run_id)

    def release_all(self) -> None:
        for run_id in self._claimed:
            self._holders.release(run_id)
        self._claimed.clear()


def _execute(command: _Command, claims: _Claims) -> int:
    name = command.args.command
    try:
        if name in HOLDING_COMMANDS and name != "run":  # run claims once it creates its run
            run_id = RunId.parse(command.args.run_id)
            command.store.load(run_id)  # an unknown run is a usage error, not a claim
            claims.claim(run_id)
        return _COMMANDS[name](command)
    except RunPlanningError as exc:
        return _planning_failed(exc)
    except DispatchTimeoutError as exc:
        return _fail(f"{exc}; continue with: {PROG} resume {exc.run_id}", EXIT_TIMEOUT)
    except KeyboardInterrupt:
        return _fail(
            f"interrupted; the run is saved: find it with `{PROG} list --parent "
            f"{command.parent}` and continue with `{PROG} resume <run-id>`",
            EXIT_INTERRUPTED,
        )
    except RunHeldError as exc:
        return _fail(f"{exc}; stop it with `{PROG} down <run-id>`", EXIT_LOCKED)
    except (*_USAGE_ERRORS, LangGraphUnavailableError) as exc:
        return _fail(str(exc))


@dataclass(frozen=True, slots=True)
class _Command:
    args: argparse.Namespace
    parent: Path
    store: FilesystemRunStore
    deps: OrqDependencies
    holders: HeldRuns

    def harness(self) -> Harness:
        """Raises :class:`HarnessError` when the selected harness is invalid."""
        return load_selected_harness(self.args.harness, self.deps.environ)

    def plan_run(self) -> PlanRun:
        config = self.deps.load_config(self.args.config)
        base_planner = PlanTask(
            FilesystemWorkspaceStore(self.parent), config, str(self.parent), self.harness()
        )
        planner: Planner = base_planner
        if getattr(self.args, "engine", "default") == "langgraph":
            raw_db = getattr(self.args, "checkpoint_db", None)
            db_path = Path(raw_db).expanduser() if raw_db else None
            tid = getattr(self.args, "thread_id", None)
            if tid is None and hasattr(self.args, "task"):
                tid = stable_thread_id(
                    self.args.task,
                    ticket=getattr(self.args, "ticket", None),
                    parent_dir=str(self.parent),
                )
            planner = LangGraphPlanner(
                base_planner,
                environ=self.deps.environ,
                config=config,
                checkpoint_db=db_path,
                thread_id=tid,
                resume=bool(getattr(self.args, "resume", False)),
            )
        return PlanRun(
            self.store,
            planner,
            self.deps.runners(self.args),
            self.deps.notifier,
            self.deps.clock,
            parent_dir=str(self.parent),
        )

    def dispatch_run(self) -> DispatchRun:
        """Raises :class:`FlowError` without ``HERDR_WORKSPACE_ID``."""
        if not self.deps.environ.get(WORKSPACE_ENV):
            raise FlowError(
                f"{WORKSPACE_ENV} is not set: run {PROG} from a herdr pane (herdr-flow opens "
                "each task's worktree as a tab of your workspace)"
            )
        config = self.deps.load_config(self.args.config)
        max_parallel = self.args.max_parallel or (
            config.max_parallel if config is not None else DEFAULT_MAX_PARALLEL
        )
        settings = DispatchSettings(
            max_parallel=max_parallel,
            poll_s=self.args.poll,
            timeout_s=self.args.timeout,
            bases=self._bases(config),
            trusted_repos=frozenset(config.repos)
            if config and self.args.trust_repository
            else frozenset(),
        )
        return DispatchRun(
            self.store,
            self.deps.flows(),
            self.deps.notifier,
            self.deps.clock,
            self.deps.ticker,
            settings=settings,
        )

    def verify_run(self) -> VerifyRun:
        """Raises :class:`FlowError` when the parent cannot be verified (no manifest, a
        development repo without base branch, an ambiguous QA client)."""
        args = self.args
        config = self.deps.load_config(args.config)
        repos, qa = self._verification_targets(config)
        tools = self.deps.verification(args)
        planner = self.deps.runners(args)(_warn_switch, fallback_active=False)
        steps = VerificationSteps(
            integrate=IntegrateRun(tools.git, tools.host),
            dependencies=tools.dependencies,
            stack=RunStack(tools.git, tools.stack, timeout_s=args.stack_timeout),
            e2e=RunE2e(
                planner,
                tools.e2e_agent,
                tools.e2e,
                guard=GuardE2eTest(tools.inspector, tools.analyzer),
                timeout_s=args.e2e_timeout,
                harness=self.harness(),
            ),
            env=tools.env,
        )
        settings = VerifySettings(
            repos=repos,
            qa=qa,
            qa_contract=_read_optional(Path(qa.checkout) / QA_CONTRACT) if qa else None,
            keep_integ=args.keep_integ,
            comment_prs=args.comment_prs,
            env_files=self._env_files(config),
        )
        return VerifyRun(
            self.store,
            steps,
            evidence=lambda run_dir: FilesystemEvidence(Path(run_dir) / EVIDENCE_DIR),
            host=tools.host,
            notifier=self.deps.notifier,
            wall=self.deps.clock,
            settings=settings,
        )

    def _env_files(self, config: FlowConfig | None) -> tuple[EnvCopy, ...]:
        """The parent's ``verification.copy_files`` allowlist (none without flow.json or
        a ``parents`` entry for this folder). Raises :class:`FlowError` when unsafe."""
        if config is None:
            return ()
        key = config.parent_key_at(str(self.parent))
        return config.verification_copy_files(key) if key is not None else ()

    def _verification_targets(
        self, config: FlowConfig | None
    ) -> tuple[tuple[DevRepo, ...], QaTarget | None]:
        manifest = FilesystemWorkspaceStore(self.parent).load_manifest()
        if manifest is None:
            raise FlowError(f"{self.parent}: no .herdr/manifest.json (run herdr-init first)")
        bases = self._bases(config)
        repos: list[DevRepo] = []
        qa: QaTarget | None = None
        for key, target in targets_from(manifest, config, str(self.parent)).items():
            checkout = self._checkout(config, key, target.profile.path)
            side = side_of(target.kinds)
            harness = target.profile.qa
            if side is not None:
                base = bases.get(key)
                if not base:
                    raise FlowError(f"repo {key}: no base branch (set base_branch in flow.json)")
                e2e = side == "front" and RepoKind.E2E in target.kinds
                repos.append(DevRepo(key, checkout, base, side, e2e))
            elif qa is None and harness is not None and harness.up_script:
                client = self._qa_client(harness, key)
                qa = QaTarget(key, checkout, client, harness.up_script, QA_CONTRACT)
        return tuple(repos), qa

    def _checkout(self, config: FlowConfig | None, key: str, relative: str) -> str:
        """The repo's flow.json ``path``, else its folder under the parent."""
        try:
            path = config.repo_entry(key).get("path") if config is not None else None
        except FlowError:
            path = None
        return path if isinstance(path, str) and path else str(self.parent / relative)

    def _qa_client(self, harness: QaHarness, key: str) -> str:
        clients = [PurePosixPath(m).stem for m in harness.manifests]
        wanted = self.args.qa_client
        if wanted:
            if wanted not in clients:
                raise FlowError(f"{key}: no client manifest {wanted!r} (has {clients})")
            return wanted
        if len(clients) == 1:
            return clients[0]
        named = self.parent.name.lower()
        if named in clients:
            return named
        raise FlowError(f"{key}: several QA clients {clients}: pass --qa-client")

    def _bases(self, config: FlowConfig | None) -> dict[str, str]:
        """``repo key -> base branch``: flow.json's ``base_branch``, else the manifest's."""
        manifest = FilesystemWorkspaceStore(self.parent).load_manifest()
        if manifest is None:
            return {}
        bases: dict[str, str] = {}
        for key, target in targets_from(manifest, config, str(self.parent)).items():
            configured = config.repo_base_branch(key) if config is not None else None
            base = configured or target.profile.base_branch
            if base:
                bases[key] = base
        return bases


def _plan(command: _Command) -> int:
    args = command.args
    state = command.plan_run().start(args.task, ticket=args.ticket, explore=args.explore)
    return _print_run(command.store, state, args.json)


def _run(command: _Command) -> int:
    args = command.args
    if not args.yes and not command.deps.interactive():
        return _fail("no terminal to confirm the dispatch: pass --yes to dispatch without asking")
    dispatch = command.dispatch_run()  # refuses before planning when it could not dispatch
    verify = command.verify_run()  # likewise when the parent could not be verified
    state = command.plan_run().start(args.task, ticket=args.ticket, explore=args.explore)
    plan = command.store.load_plan(state.run_id)
    print(render_run(state, plan, command.store.run_dir(state.run_id)))
    if not args.yes:
        count = len(plan.tasks) if plan else 0
        answer = command.deps.ask(f"Dispatch {count} task(s) to herdr-flow? [y/N] ")
        if answer.strip().lower() not in {"y", "yes", "s", "si", "sí"}:
            print(f"not dispatched; the run stays planned: {PROG} resume {state.run_id}")
            return EXIT_OK
    state = dispatch.run(state)
    if state.phase is RunPhase.INTEGRATING:
        print(f"run {state.run_id}: every task has an open PR; verifying", flush=True)
        state = verify.run(state)
    return _finished(command, state)


def _verify(command: _Command) -> int:
    state = command.store.load(RunId.parse(command.args.run_id))
    return _finished(command, command.verify_run().run(state))


def _resume(command: _Command) -> int:
    handlers = default_handlers(command.plan_run(), command.dispatch_run, command.verify_run)
    outcome = ResumeRun(command.store, handlers).resume(RunId.parse(command.args.run_id))
    code = _print_run(command.store, outcome.state, command.args.json, outcome.message)
    return _failure_code(outcome.state) if outcome.state.phase is RunPhase.FAILED else code


def _finished(command: _Command, state: RunState) -> int:
    _print_run(command.store, state, command.args.json)
    if state.phase is RunPhase.FAILED:
        return _fail(f"run {state.run_id} failed: {state.error}", _failure_code(state))
    print(f"run {state.run_id} {state.phase.value}")
    return EXIT_OK


def _failure_code(state: RunState) -> int:
    """A run that failed with every PR open failed its verification."""
    every_pr = bool(state.tasks) and all(
        r.status is TaskStatus.PR_OPEN for r in state.tasks.values()
    )
    return EXIT_VERIFY_FAILED if every_pr else EXIT_RUN_FAILED


def _show(command: _Command) -> int:
    state = command.store.load(RunId.parse(command.args.run_id))
    return _print_run(command.store, state, command.args.json)


def _report(command: _Command) -> int:
    return run_report(command.store, command.args, environ=command.deps.environ)


def _plan_threads(command: _Command) -> int:
    args = command.args
    db_path = (
        Path(args.checkpoint_db).expanduser()
        if args.checkpoint_db
        else default_checkpoint_db_path(command.deps.environ)
    )
    if args.prune:
        deleted = prune_plan_threads(db_path, thread_id=args.thread_id, keep_latest=args.keep)
        if args.json:
            print(json.dumps({"db": str(db_path), "deleted": deleted}, indent=2))
        else:
            print(f"pruned {deleted} thread(s) from {db_path}")
        return EXIT_OK
    threads = list_plan_threads(db_path)
    if args.json:
        print(
            json.dumps(
                {"db": str(db_path), "threads": [t.to_document() for t in threads]},
                indent=2,
            )
        )
        return EXIT_OK
    if not threads:
        print(f"no checkpointed plan threads in {db_path}")
        return EXIT_OK
    for info in threads:
        nxt = ",".join(info.next_nodes) or "-"
        print(
            f"{info.thread_id}  checkpoints={info.checkpoints}  "
            f"status={info.status or '-'}  next={nxt}"
        )
    return EXIT_OK


def _list(command: _Command) -> int:
    store = command.store
    for run_id in store.list_ids():
        try:
            state = store.load(run_id)
        except RunStateFormatError as exc:
            print(f"{run_id}  unreadable: {exc}")
            continue
        task = state.task.strip().splitlines()[0][:60] if state.task.strip() else ""
        print(f"{run_id}  {state.phase.value}  {state.backend or '-'}  {task}")
    return EXIT_OK


def _down(command: _Command) -> int:
    args = command.args
    run_id = RunId.parse(args.run_id)
    stop = StopRun(
        command.store, command.deps.flows(), command.holders, command.deps.clock, wait_s=args.wait
    )
    if args.dry_run:
        plan = stop.plan(run_id, cancel=args.cancel)
        document = {
            "run_id": str(run_id),
            "phase": plan.phase.value,
            "holder": plan.holder,
            "would_close": list(plan.flow_keys),
            "keep_state": not plan.cancel,
            "would_cancel": plan.cancel,
        }
        print(json.dumps(document, indent=1, ensure_ascii=False))
        return EXIT_OK
    try:
        outcome = stop.stop(run_id, cancel=args.cancel)
    except HolderStillRunningError as exc:
        return _fail(f"{exc}; stop it with `kill -TERM {exc.pid}`", EXIT_TIMEOUT)
    if outcome.plan.holder is not None:
        print(f"herdr-orq pid {outcome.plan.holder} interrupted")
    for key in outcome.closed:
        print(f"  - {key}: down")
    for failure in outcome.failed:
        print(f"{PROG}: could not close {failure}", file=sys.stderr)
    phase = outcome.state.phase
    if args.cancel and phase is RunPhase.CANCELLED:
        print(f"run {run_id} cancelled")
    elif phase in RESUMABLE_AFTER_DOWN:
        print(f"run {run_id} stopped ({phase.value}); continue with: {PROG} resume {run_id}")
    else:
        print(f"run {run_id} stopped ({phase.value})")
    return EXIT_HERDR if outcome.failed else EXIT_OK


def _propose(command: _Command) -> int:
    runner = command.deps.runners(command.args)(_warn_proposer_switch, fallback_active=False)
    try:
        return run_propose(
            command.store,
            command.args,
            parent=command.parent,
            environ=command.deps.environ,
            runner=runner,
        )
    except NothingToProposeError as exc:
        return _fail(str(exc), EXIT_NOTHING_TO_PROPOSE)
    except AgentRunnerError as exc:
        return _fail(str(exc), EXIT_AGENT)


def _warn_proposer_switch(switch: BackendSwitch) -> None:
    print(
        f"{PROG}: {switch.from_backend} hit a quota ({switch.reason}); the proposal "
        f"continues with {switch.to_backend}",
        file=sys.stderr,
    )


_COMMANDS: dict[str, Callable[[_Command], int]] = {
    "down": _down,
    "report": _report,
    "failures": lambda command: run_failures(command.store, command.args),
    "drain-patterns": lambda command: run_drain_patterns(command.args),
    "gate": lambda command: run_gate(command.store, command.args),
    "propose": _propose,
    "traces": lambda command: run_traces(command.args),
    "label-reviews": lambda command: run_label(command.args),
    "eval-reviews": lambda command: run_eval(command.args),
    "eval-skill-ab": lambda command: run_eval_ab(command.args, environ=command.deps.environ),
    "eval-dataset": lambda command: run_eval_dataset(command.args, environ=command.deps.environ),
    "eval-traces": lambda command: run_eval_traces(command.args),
    "plan": _plan,
    "run": _run,
    "resume": _resume,
    "verify": _verify,
    "show": _show,
    "list": _list,
    "plan-threads": _plan_threads,
}


def _fail(message: str, code: int = EXIT_USAGE) -> int:
    print(f"{PROG}: {message}", file=sys.stderr)
    return code


def _warn_switch(switch: BackendSwitch) -> None:
    print(
        f"{PROG}: {switch.from_backend} hit a quota ({switch.reason}); the E2E brief "
        f"continues with {switch.to_backend}",
        file=sys.stderr,
    )


def _read_optional(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _planning_failed(exc: RunPlanningError) -> int:
    cause = exc.__cause__
    code = EXIT_USAGE
    if isinstance(cause, PlanRejectedError):
        code = EXIT_PLAN_INVALID
    elif isinstance(cause, AgentRunnerError):
        code = EXIT_AGENT
    _fail(str(exc), code)
    print(f"{PROG}: the run is kept; retry with: {PROG} resume {exc.run_id}", file=sys.stderr)
    return code


def _print_run(
    store: FilesystemRunStore, state: RunState, as_json: bool, message: str | None = None
) -> int:
    plan = store.load_plan(state.run_id)
    if as_json:
        document: dict[str, object] = {
            "run": state.to_document(),
            "run_dir": str(store.run_dir(state.run_id)),
            "plan": plan.to_document() if plan else None,
        }
        if message:
            document["message"] = message
        print(json.dumps(document, indent=2, ensure_ascii=False))
        return EXIT_OK
    journal = _journal(store, state)
    print(
        render_run(
            state,
            plan,
            store.run_dir(state.run_id),
            _last(journal, "env_files", "installed"),
            _guard(journal),
            integration_refs=_integration_refs(journal),
        )
    )
    if message:
        print(message)
    return EXIT_OK


def _journal(store: FilesystemRunStore, state: RunState) -> list[JournalEntry]:
    try:
        return store.events(state.run_id)
    except OSError, ValueError:
        return []


def _last(journal: list[JournalEntry], kind: str, key: str) -> str | None:
    """A detail of the run's last ``kind`` event (``env_files``: the installed paths)."""
    values = [e.detail.get(key) for e in journal if e.kind == kind]
    return values[-1] if values else None


def _guard(journal: list[JournalEntry]) -> str | None:
    """The last verification's guard checks: ``rejected (draft rejected (2 findings))``."""
    verdict, rounds = _last(journal, "guard", "verdict"), _last(journal, "guard", "rounds")
    return f"{verdict} ({rounds})" if verdict and rounds else verdict


def _integration_refs(journal: list[JournalEntry]) -> dict[str, str]:
    """``task id -> ref`` the last integration merged: ``origin/b-part4 (stack top)``."""
    refs: dict[str, str] = {}
    for entry in journal:
        task, ref = entry.detail.get("task"), entry.detail.get("ref")
        if entry.kind == "integration_ref" and task and ref:
            top = entry.detail.get("stack_top") == "yes"
            refs[task] = f"{ref} (stack top)" if top else ref
    return refs


def render_run(  # noqa: PLR0913 (one optional fact per journal-derived line)
    state: RunState,
    plan: Plan | None,
    run_dir: Path,
    env_files: str | None = None,
    guard: str | None = None,
    *,
    integration_refs: Mapping[str, str] | None = None,
) -> str:
    backend = state.backend or "-"
    if state.fallback_activated_at:
        backend += f" (fallback since {state.fallback_activated_at})"
    lines = [
        f"{PROG}: run {state.run_id} {state.phase.value} by {backend}"
        if plan
        else f"{PROG}: run {state.run_id}",
        f"  phase: {state.phase.value}",
        f"  dir: {run_dir}",
    ]
    if state.ticket:
        lines.append(f"  ticket: {state.ticket}")
    if state.error:
        lines.append(f"  last error: {state.error}")
    if state.phase is RunPhase.FAILED and state.has_failed_tasks():
        lines.append(
            "  hint: once a human decided on the capped/failed flows, re-check them with "
            f"`{PROG} resume {state.run_id}`"
        )
    if (run_dir / REPORT_FILE).is_file():
        lines.append(f"  report: {run_dir / REPORT_FILE}")
    if env_files:
        lines.append(f"  env files: {env_files}")
    if guard:
        lines.append(f"  guard: {guard}")
    if plan is None:
        return "\n".join(lines)
    lines += [
        f"  scope: {plan.scope}",
        f"  contract: {CONTRACT_FILE if plan.api_contract else 'none'}",
        "  tasks (dependency order):",
    ]
    for task_id in topological_order(plan):
        task = plan.task(task_id)
        if task is not None:
            deps = ", ".join(task.depends_on) or "-"
            lines.append(f"    {task.id}  {task.repo}  {task.branch}  deps: {deps}  {task.title}")
            record = state.tasks.get(task_id)
            if record is not None:
                lines.append(
                    f"      status: {record.status.value}  suffix: {record.agent_suffix or '-'}"
                    f"  base: {record.base or '-'}  pr: {record.pr_url or '-'}"
                    + (f"  ({record.detail})" if record.detail else "")
                )
            integ = (integration_refs or {}).get(task_id)
            if integ:
                lines.append(f"      integrated from: {integ}")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())

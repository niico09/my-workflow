#!/usr/bin/env python3
# pyright: basic
"""herdr-flow — deterministic findings relay with a hard round cap.

The problem this solves: QA, code review and validation need to tell the coding
agent what is wrong, but agent-to-agent prompting is an unbounded conversation.
Two agents that can each prompt the other will ping-pong until someone spends
real money, and `--wait` only serialises them, it never caps the count.

So the relay is a script, not an agent. Workers post findings to a file inbox;
`drain` concatenates them into exactly one prompt, sends it to the worker, and
counts the round. At the cap it stops talking to agents and notifies the human.

    echo "N+1 en OrderService.list()" | herdr-flow post acme-be qa
    herdr-flow status
    herdr-flow drain acme-be --dry-run     # print the prompt, send nothing
    herdr-flow drain acme-be               # one prompt, one round
    herdr-flow reset acme-be               # new task, back to round 0
    herdr-flow purge acme-be --yes         # delete its findings for good
    herdr-flow purge --all --yes           # every flow, no archive
    herdr-flow down acme-be                # end the flow: close its agents, then reset

Rules that make the loop structurally impossible:

  * only `drain` calls `herdr agent prompt`, and only once per run;
  * QA/review/validator never need the worker's name, so they cannot open a
    dialogue even if they wanted to;
  * the round cap is an `if`, not a prompt instruction, so no model can ignore
    it; hitting the cap notifies the human and never injects another turn.

Flow keys: every command takes a key shaped `repo[@branch][#instance]`.

  * `repo` alone drives the repo's own developer/qa/review agents in the workspace
    named by its `layout` recipe;
  * `repo@branch` is one flow with its own Git worktree: `arm` creates (or reopens)
    that worktree and splits its panes, so parallel flows never share files. The
    repo entry needs `path` (its main checkout) for this. herdr only knows how to
    open a worktree as a workspace of its own; `arm` moves that pane into a new
    tab of the workspace you ran it from, so parallel flows stay next to their
    repo instead of littering the sidebar with one space each;
  * `repo#2` is a second parallel flow over the same checkout, for work that does
    not touch the same files.

Each key owns its own inbox and round counter, so parallel flows never see each
other's findings. Agent names must be unique among live agents and fit herdr's
32-character limit, so the suffix is never truncated: a branch that does not fit
is an error naming the available budget, and `arm` refuses before applying a
layout when the flow's agents are already alive.

Exit codes: 0 ok, 1 usage/config error, 3 round cap reached (human decides),
4 gate refused the commit, 5 herdr refused or is unreachable, 6 another drain holds
the lock, 7 `wait` timed out (see herdr_kit.cli.exit_codes).

Config: ~/.config/herdr/flow.json

    { "defaults": { "max_rounds": 2, "timeout_ms": 900000 },
      "repos": { "acme-be": { "worker": "acme-be-1", "cwd": "/abs/Acme-be" } } }

Requires: herdr running, python3 (stdlib only).
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.adapters.atomic_file import write_atomic
from herdr_kit.adapters.flow_config_file import DEFAULT_CONFIG_PATH, load_flow_config
from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.adapters.fs_harness import HARNESS_ENV, load_selected_harness
from herdr_kit.adapters.herdr_cli import HerdrCli
from herdr_kit.adapters.overlay_baseline import (
    OverlayBaseline,
    changed_paths,
    merge_base,
    sweep_scratch,
)
from herdr_kit.adapters.task_file import read_task_file
from herdr_kit.cli.exit_codes import (
    EXIT_ALREADY_ARMED,
    EXIT_CAP,
    EXIT_GATE,
    EXIT_HERDR,
    EXIT_LOCKED,
    EXIT_OK,
    EXIT_USAGE,
)
from herdr_kit.cli.flow_wait import add_wait_parser
from herdr_kit.flow.application.onboarding import ONBOARDING_TEMPLATES, DeveloperOnboarding
from herdr_kit.flow.application.precheck_baseline import with_pre_existing
from herdr_kit.flow.domain.baseline import baseline_enabled, moves_dependencies
from herdr_kit.flow.domain.checks_gate import (
    CheckRunResult,
    PrecheckOutcome,
    PreReviewCheck,
    evaluate_prechecks,
    format_precheck_finding,
    format_precheck_hold,
    parse_pre_review_checks,
)
from herdr_kit.flow.domain.config import DEFAULT_TIMEOUT_MS, ROLE_RE, FlowConfig
from herdr_kit.flow.domain.delivery import (
    DeliveryIssue,
    ObservedPr,
    branch_key_message,
    check_delivery,
)
from herdr_kit.flow.domain.errors import AgentSuffixInUseError, AlreadyArmedError, FlowError
from herdr_kit.flow.domain.flow_key import MAX_AGENT_NAME, FlowKey, resolve_agents, slugify  # noqa: F401
from herdr_kit.flow.domain.implementation_notes import read_implementation_notes
from herdr_kit.flow.domain.impossible import CapReport, mask_secrets, render_impossible
from herdr_kit.flow.domain.scope_check import out_of_scope, parse_touches, scope_warning
from herdr_kit.flow.domain.spec_check import format_criteria, parse_acceptance_criteria
from herdr_kit.flow.domain.test_integrity import (
    DEFAULT_TEST_INTEGRITY_SEVERITY,
    TestIntegritySeverity,
    analyze_test_integrity_diff,
    integrity_check_as_precheck,
    parse_test_integrity_severity,
    render_test_integrity_report,
)
from herdr_kit.flow.domain.tests_gate import (
    MAX_OUTPUT_CHARS,
    Change,
    classify,
    executed_count,
    judge_tests,
    untested_warning,
)
from herdr_kit.flow.domain.verify_convention import (
    VerificationSummary,
    VerifyConfig,
    format_verification_section,
    parse_verify_config,
    verify_as_precheck,
)
from herdr_kit.harness.domain.harness import HarnessError

# MAX_AGENT_NAME and slugify stay importable from here for callers of the legacy surface.
from herdr_kit.shared.ports.herdr import HerdrClient, HerdrError, Pane, Worktree
from herdr_kit.verification.domain.secrets import SECRET_KEY_HINTS, env_values, redact

if TYPE_CHECKING:
    from herdr_kit.harness.domain.harness import Harness

DEFAULT_CONFIG = DEFAULT_CONFIG_PATH

# The legacy module's one herdr client: stateless, so a module constant is safe.
HERDR: HerdrClient = HerdrCli()


FLOW_TEMPLATES = (
    "flow.commit_msg_infer",
    "flow.commit_msg_key",
    "flow.delivery",
    "flow.developer_contract",
    "flow.findings",
    "flow.findings_apply",
    "flow.findings_approved",
    "flow.gate_brief",
    "flow.gate_skills",
    "flow.orchestrator_brief",
    "flow.pr_new",
    "flow.pr_open",
    "flow.stacked_delivery",
    "flow.stacked_first_new",
    "flow.stacked_first_open",
    *ONBOARDING_TEMPLATES,
)
"""Every harness template herdr-flow renders: checked once, when the harness loads."""


@cache
def _harness() -> Harness:
    """The harness every flow prompt is rendered from: ``$HERDR_HARNESS`` or the bundled one."""
    try:
        harness = load_selected_harness(None, os.environ)
        harness.require(FLOW_TEMPLATES)
    except HarnessError as exc:
        raise FlowError(f"{HARNESS_ENV}: {exc}") from exc
    return harness


def __getattr__(name: str) -> str:
    """`DEVELOPER_CONTRACT` stays importable as the legacy `str.format` template ({key})."""
    if name == "DEVELOPER_CONTRACT":
        return _harness().render("flow.developer_contract", flow_key="{key}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# --------------------------------------------------------------------------- #
# paths and config
# --------------------------------------------------------------------------- #


def default_state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "herdr" / "flow"


def load_config(path: str) -> dict:
    return dict(load_flow_config(path).document)


def validate_agent_names(config: dict) -> None:
    FlowConfig(config).validate_agent_names()


def repo_config(config: dict, name: str) -> dict:
    settings = FlowConfig(config).repo_settings(name)
    return {
        "name": settings.name,
        "worker": settings.worker,
        "max_rounds": settings.max_rounds,
        "timeout_ms": settings.timeout_ms,
    }


def repo_gates(config: dict, name: str) -> dict:
    """role -> agent name. Optional: a repo may run without review gates."""
    return FlowConfig(config).repo_gates(name)


RepoState = FilesystemFlowState


# --------------------------------------------------------------------------- #
# prompt building — deterministic, no model involved
# --------------------------------------------------------------------------- #


def build_prompt(repo: dict, round_number: int, files: list[Path]) -> str:
    return _findings_prompt(repo, round_number, files, "flow.findings_apply")


def approved_findings_prompt(repo: dict, round_number: int, files: list[Path]) -> str:
    """Minor findings on an approved diff: handed over as information, not to apply."""
    return _findings_prompt(repo, round_number, files, "flow.findings_approved")


def _findings_prompt(repo: dict, round_number: int, files: list[Path], instruction: str) -> str:
    findings = "".join(
        f"\n=== {path.name.split('-')[0]} ({path.name}) ===\n"
        f"{path.read_text(encoding='utf-8').strip()}\n"
        for path in files
    )
    return _harness().render(
        "flow.findings",
        repo=repo["name"],
        round=str(round_number),
        max_rounds=str(repo["max_rounds"]),
        instruction=_harness().render(instruction),
        findings=findings,
    )


def developer_contract(key: str) -> str:
    return _harness().render("flow.developer_contract", flow_key=key)


def _with_notes_instruction(message: str, state: RepoState) -> str:
    """Tell the developer where to log departures from the task (flow state, not the repo)."""
    note = _harness().render(
        "flow.developer_notes", notes_path=str(state.implementation_notes_file)
    )
    return message.rstrip("\n") + "\n\n" + note.rstrip("\n")


def _implementation_notes(state: RepoState, cwd: str | None) -> str | None:
    """The flow's notes, masked like other flow output, or None when absent or blank."""
    text = read_implementation_notes(state.implementation_notes_file)
    if text is None:
        return None
    text = mask_secrets(text)
    return _redact_flow_text(text, cwd) if cwd else text


def build_brief(
    repo: dict,
    role: str,
    round_number: int,
    profile: dict | None = None,
    cwd: str | None = None,
    diff_hash: str | None = None,
    *,
    state: RepoState | None = None,
) -> str:
    """The other half of the loop: tell a gate there is work, and teach it the only channel.

    With `state`, a gate whose profile says `"spec": "required"` also gets the task's
    acceptance criteria (see :func:`_with_spec_check`).
    """
    profile = profile or {}
    skills = profile.get("skills") or []
    skills_block = ""
    if skills:
        skills_block = (
            _harness().render(
                "flow.gate_skills", skills="\n".join(f"  - {path}" for path in skills)
            )
            + "\n\n"
        )
    brief = _harness().render(
        "flow.gate_brief",
        repo=repo["name"],
        role=role,
        round=str(round_number),
        tag=diff_hash or "-",
        focus=str(profile.get("focus", role)),
        skills_block=skills_block,
        where=cwd or repo.get("path") or ".",
    )
    if profile.get("tests") == "required":
        brief = _with_test_evidence(brief, diff_hash or "-")
    if state is not None and profile.get("spec") == "required":
        brief = _with_spec_check(brief, repo, role, state, diff_hash or "-")
    if state is not None and diff_hash:
        brief = _with_verify_evidence(brief, state, diff_hash)
    if state is not None:
        brief = _with_implementation_notes(brief, state, cwd)
    return brief


def _with_implementation_notes(brief: str, state: RepoState, cwd: str | None) -> str:
    """Append the developer's implementation notes when the log exists and is not empty."""
    notes = _implementation_notes(state, cwd)
    if notes is None:
        return brief
    section = _harness().render(
        "flow.gate_notes",
        notes_path=str(state.implementation_notes_file),
        notes=notes,
    )
    return brief.rstrip("\n") + "\n\n" + section.rstrip("\n") + "\n"


def _with_verify_evidence(brief: str, state: RepoState, diff_hash: str) -> str:
    """Append where this diff's runtime verification summary and artifacts are.

    Only when a readable `verify_summary.<diff>.json` exists for this exact diff; a flow
    without runtime verification, or a diff not verified yet, gets the brief unchanged.
    """
    summary = _read_verify_summary(state, diff_hash)
    if summary is None:
        return brief
    checks = "\n".join(f"- {name}: {status}" for name, status in summary.checks) or "- (none)"
    artifacts = "\n".join(f"- `{path}`" for path in summary.artifacts) or "- (none)"
    feature_map = (
        f"\nFeature map: `{summary.feature_map}`\n" if summary.feature_map is not None else ""
    )
    section = _harness().render(
        "flow.gate_verify",
        summary_path=str(state.root / f"verify_summary.{diff_hash}.json"),
        checks=checks,
        feature_map=feature_map,
        artifacts=artifacts,
    )
    return brief.rstrip("\n") + "\n\n" + section.rstrip("\n") + "\n"


def _with_spec_check(brief: str, repo: dict, role: str, state: RepoState, tag: str) -> str:
    """Append the spec check when the flow has a task with acceptance criteria.

    A flow armed without `--task-file`, or whose task has no acceptance criteria, is
    exempt: the brief stays exactly as it was.
    """
    criteria = parse_acceptance_criteria(state.task())
    if not criteria:
        return brief
    section = _harness().render(
        "flow.gate_spec",
        repo=repo["name"],
        role=role,
        tag=tag,
        task_path=str(state.task_file),
        criteria=format_criteria(criteria),
    )
    return brief.rstrip("\n") + "\n\n" + section.rstrip("\n") + "\n"


_VERDICT_STEP = "Al final, SIEMPRE, publicá tu veredicto"


def _with_test_evidence(brief: str, tag: str) -> str:
    """Tell a gate whose profile says ``"tests": "required"`` to keep its test run's output.

    The lines go right before the verdict step of the rendered ``flow.gate_brief``, so the
    harness keeps owning the brief's text; a brief without that step gets them at the end.
    """
    out = f"/tmp/herdr-tests-{tag}.txt"  # noqa: S108 (the gate's own scratch file)
    block = "\n".join(
        [
            "Tests: corré la suite completa del repo (pytest, jest, vitest...) y guardá su salida:",
            f"    <comando de tests> > {out} 2>&1",
            f"Un --pass necesita esa salida: --tests-output {out}. Con 0 tests ejecutados, o menos",
            "que la base, el pass se convierte en fail (solo se exceptúan los diffs de docs o config).",
            "",
            "",
        ]
    )
    at = brief.find(_VERDICT_STEP)
    if at < 0:
        return brief.rstrip("\n") + "\n\n" + block.rstrip("\n")
    return brief[:at] + block + brief[at:]


# --------------------------------------------------------------------------- #
# uncommitted candidate: the exact bytes a commit would take
# --------------------------------------------------------------------------- #


def candidate_tree(cwd: str, index_dir: Path | None = None) -> tuple[str, str]:
    """(tree of the working tree incl. untracked non-ignored files, tree of HEAD).

    Built in a throwaway index, so the hash does not depend on what is staged and
    `git commit -a` inside the pre-commit hook sees the same hash the gates saw.
    The watcher passes `index_dir` to keep a stat-cached index per checkout instead.
    """
    import tempfile

    with tempfile.TemporaryDirectory(prefix="herdr-flow-") as tmp:
        env = {k: v for k, v in os.environ.items() if k != "GIT_INDEX_FILE"}
        index = Path(tmp) / "index"
        if index_dir is not None:
            index_dir.mkdir(parents=True, exist_ok=True)
            index = index_dir / (hashlib.sha1(cwd.encode()).hexdigest()[:12] + ".index")
        env["GIT_INDEX_FILE"] = str(index)
        head = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--verify", "-q", "HEAD^{tree}"],
            capture_output=True,
            text=True,
            env=env,
        ).stdout.strip()
        steps = ([["read-tree", "HEAD"]] if head and not index.exists() else []) + [
            ["add", "-A"],
            ["write-tree"],
        ]
        out = ""
        for args in steps:
            proc = subprocess.run(
                ["git", "-C", cwd, *args], capture_output=True, text=True, env=env
            )
            if proc.returncode != 0:
                raise FlowError(f"git {' '.join(args)} failed in {cwd}: {proc.stderr.strip()}")
            out = proc.stdout.strip()
        return out, head


def candidate_hash(cwd: str, index_dir: Path | None = None) -> str:
    return candidate_tree(cwd, index_dir)[0][:16]


def has_candidate(cwd: str, index_dir: Path | None = None) -> bool:
    tree, head = candidate_tree(cwd, index_dir)
    return tree != head


def flow_cwd(state: "RepoState", repo: dict) -> str:
    if state.cwd_file.exists():
        value = state.cwd_file.read_text(encoding="utf-8").strip()
        if value:
            return value
    if not repo.get("path"):
        raise FlowError(f"{repo['name']}: no cwd recorded (run arm) and no 'path' in flow.json")
    return repo["path"]


def gate_profiles(config: dict) -> dict:
    return (config.get("defaults") or {}).get("gate_profiles") or {}


def verdicts_for(state: "RepoState", roles: list[str], diff_hash: str) -> dict:
    """role -> 'pass' | 'fail' | None for one diff hash."""
    result = {}
    for role in roles:
        path = state.verdict_dir / f"{role}.{diff_hash}"
        result[role] = path.read_text(encoding="utf-8").strip() if path.exists() else None
    return result


def elapsed_ms(start: float) -> int:
    """Milliseconds since a ``time.monotonic()`` reading (for the events' ``duration_ms``)."""
    return max(0, round((time.monotonic() - start) * 1000))


def prompt_gates(
    repo: dict,
    briefs: list[tuple[str, str]],
    parallel: bool,
    state: "RepoState | None" = None,
    round_number: int | None = None,
) -> list[tuple[str, str]]:
    """Send each brief with --wait. Returns [(role, error)] for the gates that failed.

    With a ``state``, each gate's prompt is journaled as a timed ``gate`` event (ok/error).
    """
    errors: list[tuple[str, str]] = []

    def one(role: str, brief: str) -> None:
        start = time.monotonic()
        outcome = HERDR.prompt_agent(repo["gates"][role], brief, repo["timeout_ms"])
        if state is not None:
            state.record_event(
                role,
                "gate",
                "ok" if outcome.ok else "error",
                round_number,
                duration_ms=elapsed_ms(start),
            )
        if not outcome.ok:
            errors.append((role, outcome.detail))

    if not parallel:
        for role, brief in briefs:
            one(role, brief)
            if errors:
                break
        return errors
    threads = [threading.Thread(target=one, args=pair) for pair in briefs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors


def archive_findings(state: RepoState, files: list[Path], round_number: int) -> Path:
    target = state.archive / f"r{round_number}"
    target.mkdir(parents=True, exist_ok=True)
    for path in files:
        shutil.move(str(path), str(target / path.name))
    return target


def reset_state(state: RepoState) -> tuple[int, Path | None]:
    """Archive pending findings and zero the round: the single meaning of "new task".

    `reset` and `down` both end a task, so they must not drift apart: both archive
    the inbox, both clear the reviewed marker, neither keeps a stale round.
    """
    files = state.pending()
    moved = None
    if files:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        target = state.archive / f"reset-{stamp}"
        target.mkdir(parents=True, exist_ok=True)
        for path in files:
            shutil.move(str(path), str(target / path.name))
        moved = target
    state.set_round(0)
    state.set_reviewed_round(-1)
    state.clear_delivery_issue()
    state.delivery_accepted_file.unlink(missing_ok=True)
    state.clear_test_baseline()
    state.precheck_hold_file.unlink(missing_ok=True)
    state.implementation_notes_file.unlink(missing_ok=True)
    return len(files), moved


# --------------------------------------------------------------------------- #
# herdr io
# --------------------------------------------------------------------------- #


def notify_cap(state: RepoState, repo: dict, round_number: int) -> None:
    """Tell the human. Never prompt an agent: this is the whole safety property."""
    title = f"herdr-flow: {repo['name']} en el tope de rondas"
    body = (
        f"{round_number}/{repo['max_rounds']} rondas con hallazgos sin cerrar. "
        f"Revisá {state.inbox} y decidí vos."
    )
    detail = write_impossible(state, repo, round_number)
    if detail is not None:
        body += f" Detalle en {detail}."
    HERDR.notify(title, body)


def notify_precheck_hold(state: RepoState, repo: dict, outcome: PrecheckOutcome) -> None:
    """Only the human can fix what the base fails too; no agent is prompted."""
    names = ", ".join(result.check.name for result in outcome.blocking_failures)
    HERDR.notify(
        f"herdr-flow: {repo['name']} frenado por el entorno o la base",
        f"{names} falla igual sin el cambio del developer. Detalle en "
        f"{state.precheck_hold_file}. Cuando lo arregles: herdr-flow precheck {repo['name']}",
    )


def write_impossible(state: RepoState, repo: dict, round_number: int) -> Path | None:
    """Leave `<state>/<key>/IMPOSSIBLE.md` (local only, metadata and names, secrets masked).

    Best effort: the cap notification is the safety property and must go out regardless,
    so any state that cannot be read or written yields ``None`` and a warning on stderr.
    """
    try:
        return _write_impossible(state, repo, round_number)
    except (OSError, KeyError) as exc:
        print(f"herdr-flow: no pude escribir IMPOSSIBLE.md: {exc!r}", file=sys.stderr)
        return None


def _write_impossible(state: RepoState, repo: dict, round_number: int) -> Path:
    processed = state.processed_hash()
    roles = list(repo["gates"])
    verdicts = tuple(
        (role, state.verdict(role, processed) if processed else None) for role in roles
    )
    task = state.task_file
    report = CapReport(
        key=repo["name"],
        repo=repo.get("base") or repo["name"],
        round=round_number,
        max_rounds=repo["max_rounds"],
        at=datetime.now(timezone.utc).astimezone().isoformat(),
        diff_hash=processed,
        verdicts=verdicts,
        pending=tuple(path.name for path in state.pending()),
        task_path=str(task) if task.exists() else None,
        inbox=str(state.inbox),
        archive=str(state.archive),
        watch_log=str(state.watch_log),
    )
    path = state.root / "IMPOSSIBLE.md"
    write_atomic(path, render_impossible(report))
    return path


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #


def live_agents(names: list[str]) -> dict[str, str]:
    """name -> pane_id for the agents of one flow that are alive right now.

    One `agent list` covers the whole session, so a teardown never has to guess
    which workspace or tab hosts the flow, and never greps a rendered label.
    """
    wanted = set(names)
    return {
        agent.name: agent.pane_id
        for agent in HERDR.list_agents()
        if agent.name in wanted and agent.pane_id
    }


def cmd_post(args: argparse.Namespace) -> int:
    config = load_config(args.config)  # validates the file and every configured agent name
    base = split_key(args.repo)[0]
    if base not in config["repos"]:
        # A typo in the key must not create a phantom inbox nobody drains.
        raise FlowError(
            f"unknown repo {base!r} in flow key {args.repo!r} "
            f"(config has: {', '.join(sorted(config['repos']))})"
        )
    if not ROLE_RE.match(args.role):
        raise FlowError(f"role must match {ROLE_RE.pattern}, got {args.role!r}")

    body = args.message if args.message is not None else sys.stdin.read()
    body = (body or "").strip()
    if not body:
        print("herdr-flow: empty finding refused (nothing written)", file=sys.stderr)
        return EXIT_USAGE

    state = RepoState(args.state_dir, args.repo)
    state.ensure()
    state.record_event(args.role, "post", "ok", state.round())
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    base = f"{args.role}-{stamp}"
    seq = 1
    while (state.inbox / f"{base}-{seq:04d}.md").exists():
        seq += 1
    path = state.inbox / f"{base}-{seq:04d}.md"
    header = f"<!-- herdr-flow role={args.role} diff={args.diff or '-'} -->\n"
    path.write_text(header + body + "\n", encoding="utf-8")
    print(path)
    if args.diff:
        try:
            repo = resolve_flow(config, args.repo, args.state_dir)
            for line in route_late(state, repo, only=[path]):
                print(line)
        except (FlowError, HerdrError) as exc:
            print(
                f"herdr-flow: no se pudo evaluar si el hallazgo es tardío: {exc}", file=sys.stderr
            )
    return EXIT_OK


def state_keys(state_dir: Path, known: list[str]) -> list[str]:
    """Flow keys that exist only on disk: repo@branch and repo#instance flows."""
    if not state_dir.is_dir():
        return []
    return sorted(
        path.name for path in state_dir.iterdir() if path.is_dir() and path.name not in known
    )


def cmd_status(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    configured = sorted(config["repos"])
    names = [args.repo] if args.repo else configured + state_keys(args.state_dir, configured)
    print(f"{'repo':<24} {'pendientes':>10}  ronda")
    total = 0
    for name in names:
        state = RepoState(args.state_dir, name)
        pending = state.pending()
        total += len(pending)
        try:
            repo = resolve_flow(config, name, args.state_dir)
        except FlowError as exc:
            print(f"{name:<24} {len(pending):>10}  {exc}")
            continue
        print(f"{name:<24} {len(pending):>10}  {state.round()}/{repo['max_rounds']}")
        for path in pending:
            print(f"  - {path.name}")
    if not names:
        print("(no repos configured)")
    print(f"total pendientes: {total}")
    return EXIT_OK


def cmd_drain(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    repo = resolve_flow(config, args.repo, args.state_dir)
    state = RepoState(args.state_dir, args.repo)

    files = state.pending()
    if not files:
        print(f"{args.repo}: nada pendiente")
        return EXIT_OK

    current = state.round()
    if current >= repo["max_rounds"]:
        state.record_event("flow", "cap", "capped", current)
        notify_cap(state, repo, current)
        print(
            f"{args.repo}: tope de rondas ({current}/{repo['max_rounds']}). "
            "No se manda ningún prompt; los hallazgos quedan en la bandeja."
        )
        return EXIT_CAP

    prompt = build_prompt(repo, current + 1, files)
    if args.dry_run:
        print(prompt)
        print(f"[dry run] no se envió nada; la ronda sigue en {current}/{repo['max_rounds']}")
        return EXIT_OK

    handle = state.lock()
    if handle is None:
        print(f"{args.repo}: otro drain está en curso", file=sys.stderr)
        return EXIT_LOCKED
    try:
        # Another drain may have consumed the inbox between the check and the lock.
        files = state.pending()
        if not files:
            print(f"{args.repo}: nada pendiente")
            return EXIT_OK
        round_number = current + 1
        prompt = build_prompt(repo, round_number, files)

        state.set_round(round_number)
        started = time.monotonic()
        outcome = HERDR.prompt_agent(repo["worker"], prompt, repo["timeout_ms"])
        took = elapsed_ms(started)
        if not outcome.ok:
            state.set_round(current)
            state.record_event("flow", "round", "error", round_number, duration_ms=took)
            print(f"herdr-flow: herdr agent prompt failed: {outcome.detail}", file=sys.stderr)
            print(f"{args.repo}: ronda revertida a {current}, hallazgos intactos", file=sys.stderr)
            return EXIT_HERDR

        target = archive_findings(state, files, round_number)
        state.record_event("flow", "round", "sent", round_number, duration_ms=took)
        print(
            f"{args.repo}: ronda {round_number}/{repo['max_rounds']} enviada a "
            f"{repo['worker']} ({len(files)} hallazgo(s) archivados en {target})"
        )
        if round_number >= repo["max_rounds"]:
            print("próximo drain tocará el tope y te va a notificar a vos")
        return EXIT_OK
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def cmd_review(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    repo = resolve_flow(config, args.repo, args.state_dir)
    gates = repo["gates"]
    state = RepoState(args.state_dir, args.repo)

    current = state.round()
    if not gates:
        raise FlowError(f"repo {args.repo!r}: no 'gates' configured")

    if args.role:
        if args.role not in gates:
            raise FlowError(
                f"repo {args.repo!r}: unknown gate {args.role!r} (have: {', '.join(sorted(gates))})"
            )
        roles = [args.role]
    else:
        roles = list(gates)

    cwd = flow_cwd(state, repo)
    if not has_candidate(cwd):
        print(f"{args.repo}: no hay cambios sin commitear en {cwd}")
        return EXIT_OK
    diff_hash = candidate_hash(cwd)

    # The round number is not enough: a changed diff must be reviewed again.
    if not args.role and all(verdicts_for(state, roles, diff_hash).values()):
        print(f"{args.repo}: diff {diff_hash} ya revisado")
        return EXIT_OK

    profiles = gate_profiles(config)

    def briefs_now() -> list[tuple[str, str]]:
        return [
            (
                role,
                build_brief(repo, role, current, profiles.get(role), cwd, diff_hash, state=state),
            )
            for role in roles
        ]

    if args.dry_run:
        for _role, brief in briefs_now():
            print(brief)
            print()
        print(f"[dry run] no se envió nada; el diff {diff_hash} sigue sin revisar")
        return EXIT_OK

    checks = pre_review_checks_for(config, repo)
    if checks:
        was_held = state.precheck_hold_file.exists()
        outcome = _apply_precheck(
            checks,
            cwd,
            diff_hash,
            state,
            current=current,
            verify_cfg=verify_config_for(config, repo),
            base_commit=precheck_base(config, repo, state, cwd),
        )
        if not outcome.passed:
            if was_held and not outcome.needs_human:  # the watcher sends it to the developer
                state.processed_file.unlink(missing_ok=True)
            names = ", ".join(result.check.name for result in outcome.blocking_failures)
            finding = precheck_report(state, diff_hash, outcome)
            print(
                f"{args.repo}: precheck failed for diff {diff_hash}: {names} (finding: {finding})",
                file=sys.stderr,
            )
            return EXIT_GATE

    # Built after the precheck so the gates see the verification summary of this run.
    errors = prompt_gates(
        repo, briefs_now(), parallel=not args.serial, state=state, round_number=current
    )
    if errors:
        for role, detail in errors:
            print(f"herdr-flow: {gates[role]} ({role}) failed: {detail}", file=sys.stderr)
        print(f"{args.repo}: diff {diff_hash} queda sin revisar", file=sys.stderr)
        return EXIT_HERDR

    if args.role:
        print(f"{args.repo}: diff {diff_hash} revisado por {args.role} (revisión parcial)")
    else:
        state.set_reviewed_round(current)
        print(f"{args.repo}: diff {diff_hash} revisado por {', '.join(roles)}")
    return EXIT_OK


def _candidate_change(cwd: str) -> Change | None:
    paths = candidate_paths(cwd)
    return None if paths is None else classify(paths)


def run_pre_review_checks(
    checks: tuple[PreReviewCheck, ...], cwd: str
) -> tuple[CheckRunResult, ...]:
    """Run the configured commands without a shell, capturing combined output.

    Each command runs in its own session, so a timeout kills its whole process group:
    a dev server or browser it started must not outlive the check and hold its ports.
    """
    results: list[CheckRunResult] = []
    for check in checks:
        try:
            proc = subprocess.Popen(
                list(check.cmd),
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                start_new_session=True,
            )
        except OSError as exc:
            results.append(CheckRunResult(check, None, f"failed to start command: {exc}"))
            continue
        try:
            output, _ = proc.communicate(timeout=check.timeout_s)
            exit_code: int | None = proc.returncode
            timed_out = False
        except subprocess.TimeoutExpired:
            _kill_process_group(proc)
            output, _ = proc.communicate()
            exit_code = None
            timed_out = True
        output = output or ""
        executed = executed_count(output) if check.kind == "tests" else None
        results.append(
            CheckRunResult(check, exit_code, output, timed_out=timed_out, executed_tests=executed)
        )
    return tuple(results)


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    """SIGKILL the session ``proc`` leads; once all its members die the pipe closes."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)


def pre_review_checks_for(config: dict, repo: dict) -> tuple[PreReviewCheck, ...]:
    """The configured pre-review checks of ``repo``'s entry; empty when absent."""
    repos = config.get("repos") or {}
    key = repo.get("base") or repo.get("name")
    entry = repos.get(key) if isinstance(repos, dict) else None
    if not isinstance(entry, dict):
        return ()
    checks = parse_pre_review_checks(entry)
    verify_cfg = parse_verify_config(entry)
    if verify_cfg is not None:
        checks += (verify_as_precheck(verify_cfg),)
    ti_sev = parse_test_integrity_severity(entry)
    if ti_sev is not None and not any(c.name == "test-integrity" for c in checks):
        checks += (integrity_check_as_precheck(ti_sev),)
    return checks


def verify_config_for(config: dict, repo: dict) -> VerifyConfig | None:
    """The optional runtime verification config of ``repo``'s raw config entry."""
    repos = config.get("repos") or {}
    key = repo.get("base") or repo.get("name")
    entry = repos.get(key) if isinstance(repos, dict) else None
    return parse_verify_config(entry) if isinstance(entry, dict) else None


def _flow_secrets(cwd: str) -> frozenset[str]:
    """Values to mask in flow output: environment variables whose name says secret
    (``*TOKEN*``, ``*PASSWORD*``...) and every secret value of the repo's ``.env``.

    The rest of the environment is not a secret source: ``TERM_PROGRAM=herdr`` or
    ``PAGER=less`` would blank every ``.herdr/`` path and every ``unless``.
    """
    named = "\n".join(
        f"{key}={value}"
        for key, value in os.environ.items()
        if any(hint in key.upper() for hint in SECRET_KEY_HINTS)
    )
    try:
        dotenv = (Path(cwd) / ".env").read_text(encoding="utf-8", errors="replace")
    except OSError:
        dotenv = ""
    return env_values(named) | env_values(dotenv)


def _redact_flow_text(text: str, cwd: str) -> str:
    return redact(text, _flow_secrets(cwd))


_ARTIFACT_CLOCK_SLACK_S = 1.0
"""How much older than the run start an artifact may look and still count as its own: file
mtimes come from a coarser clock than ``time.time()``."""


def _collect_verify_artifacts(cwd: str, verify_cfg: VerifyConfig, since: float) -> tuple[str, ...]:
    """Files under the artifacts dir written since ``since`` (a ``time.time()`` value).

    Older files are left alone but not listed: they are evidence of an earlier run or
    another diff, never of this one.
    """
    base = Path(cwd)
    root = base / verify_cfg.artifacts_dir
    if not root.is_dir():
        return ()
    resolved_root = root.resolve()
    artifacts: list[str] = []
    for path in root.rglob("*"):
        try:
            if not path.is_file() or not path.resolve().is_relative_to(resolved_root):
                continue
            if path.stat().st_mtime < since - _ARTIFACT_CLOCK_SLACK_S:
                continue
        except OSError:
            continue
        artifacts.append(path.relative_to(base).as_posix())
    return tuple(sorted(artifacts)[:50])


def _write_verify_summary(
    cwd: str,
    diff_hash: str,
    state: "RepoState",
    outcome: PrecheckOutcome,
    verify_cfg: VerifyConfig,
    since: float,
) -> None:
    checks: list[tuple[str, str]] = []
    for result in outcome.results:
        if result in outcome.blocking_failures:
            prefix = "fail"
        elif result in outcome.warnings:
            prefix = "warn"
        else:
            checks.append((_redact_flow_text(result.check.name, cwd), "ok"))
            continue
        if result.timed_out:
            detail = f"timed out after {result.check.timeout_s:g}s"
        elif result.exit_code is None:
            detail = "did not run"
        else:
            detail = f"exit code {result.exit_code}"
        checks.append(
            (
                _redact_flow_text(result.check.name, cwd),
                _redact_flow_text(f"{prefix} ({detail})", cwd),
            )
        )
    payload = {
        "diff_hash": _redact_flow_text(diff_hash, cwd),
        "checks": [[name, status] for name, status in checks],
        "artifacts": [
            _redact_flow_text(path, cwd)
            for path in _collect_verify_artifacts(cwd, verify_cfg, since)
        ],
        "feature_map": _redact_flow_text(verify_cfg.feature_map, cwd),
    }
    state.root.mkdir(parents=True, exist_ok=True)
    write_atomic(
        state.root / f"verify_summary.{diff_hash}.json",
        json.dumps(payload, separators=(",", ":"), sort_keys=True) + "\n",
    )


def _format_precheck_warnings(diff_hash: str, outcome: PrecheckOutcome) -> str:
    lines = [
        f"<!-- herdr-flow precheck diff={diff_hash} -->",
        "minor: deterministic pre-review checks reported warnings for this diff.",
    ]
    for result in outcome.warnings:
        if result.timed_out:
            status = "timed out"
        elif result.exit_code is None:
            status = "did not run"
        else:
            status = f"exit code {result.exit_code}"
        lines.extend(
            [
                "",
                f"### {result.check.name} ({result.check.mode}) - {status}",
                f"command: `{shlex.join(result.check.cmd)}`",
            ]
        )
        tail = result.output[-1200:].rstrip()
        if tail:
            lines.extend(["```text", tail, "```"])
    return "\n".join(lines) + "\n"


@dataclass(frozen=True, slots=True)
class _PrecheckRun:
    """A judged pre-review run, not yet journaled nor materialized."""

    outcome: PrecheckOutcome
    started_monotonic: float
    started_wall: float


def precheck_base(config: dict, repo: dict, state: "RepoState", cwd: str) -> str | None:
    """The commit to compare failing prechecks with; ``None`` when off, unknown, or when the
    installed dependencies may be the diff's own."""
    entry = (config.get("repos") or {}).get(repo.get("base") or repo.get("name")) or {}
    if not baseline_enabled(config.get("defaults") or {}, entry):
        return None
    base = read_text(state.base_file) or entry.get("base_branch") or default_base(cwd)
    commit = merge_base(cwd, base)
    if commit is None or moves_dependencies(changed_paths(cwd, commit)):
        return None
    return commit


def _run_prechecks(
    checks: tuple[PreReviewCheck, ...], cwd: str, state: "RepoState", base_commit: str | None
) -> _PrecheckRun:
    """Run and judge the pre-review checks, and the failing ones on the base when given."""
    started_monotonic = time.monotonic()
    started_wall = time.time()
    results = run_pre_review_checks(checks, cwd)
    outcome = evaluate_prechecks(
        results, change=_candidate_change(cwd), baseline=state.test_baseline()
    )
    if base_commit is not None and not outcome.passed:
        state.ensure()
        with OverlayBaseline(
            cwd,
            base_commit,
            state.root,
            lambda check, where: run_pre_review_checks((check,), where)[0],
        ) as base:
            outcome = with_pre_existing(outcome, base.run)
    return _PrecheckRun(outcome, started_monotonic, started_wall)


def _record_precheck(
    run: _PrecheckRun,
    cwd: str,
    diff_hash: str,
    state: "RepoState",
    *,
    current: int,
    verify_cfg: VerifyConfig | None = None,
) -> PrecheckOutcome:
    """Journal a judged run and materialize its summary, warnings and findings."""
    outcome = run.outcome
    state.precheck_hold_file.unlink(missing_ok=True)
    if verify_cfg is not None:
        _write_verify_summary(cwd, diff_hash, state, outcome, verify_cfg, run.started_wall)
    if outcome.needs_human:
        event_result = "blocked"
    elif not outcome.passed:
        event_result = "fail"
    elif outcome.warnings:
        event_result = "warn"
    else:
        event_result = "ok"
    state.record_event(
        "flow", "precheck", event_result, current, duration_ms=elapsed_ms(run.started_monotonic)
    )
    if outcome.warnings and not outcome.needs_human:
        state.ensure()
        warning_text = _format_precheck_warnings(diff_hash, outcome)
        if verify_cfg is not None:
            warning_text = _redact_flow_text(warning_text, cwd)
        (state.inbox / f"warn-precheck-{diff_hash}.md").write_text(warning_text, encoding="utf-8")
    if outcome.needs_human:
        hold_text = _redact_flow_text(format_precheck_hold(diff_hash, outcome), cwd)
        state.precheck_hold_file.write_text(hold_text, encoding="utf-8")
    elif not outcome.passed:
        state.ensure()
        finding_text = format_precheck_finding(diff_hash, outcome)
        if verify_cfg is not None:
            finding_text = _redact_flow_text(finding_text, cwd)
        (state.inbox / f"precheck-{diff_hash}.md").write_text(finding_text, encoding="utf-8")
    return outcome


def _apply_precheck(
    checks: tuple[PreReviewCheck, ...],
    cwd: str,
    diff_hash: str,
    state: "RepoState",
    *,
    current: int,
    verify_cfg: VerifyConfig | None = None,
    base_commit: str | None = None,
) -> PrecheckOutcome:
    """Run, judge, journal and materialize findings for the pre-review checks."""
    run = _run_prechecks(checks, cwd, state, base_commit)
    return _record_precheck(run, cwd, diff_hash, state, current=current, verify_cfg=verify_cfg)


def precheck_report(state: RepoState, diff_hash: str, outcome: PrecheckOutcome) -> Path:
    """Where :func:`_record_precheck` left the details of a failed ``outcome``."""
    if outcome.needs_human:
        return state.precheck_hold_file
    return state.inbox / f"precheck-{diff_hash}.md"


def cmd_check_tests(args: argparse.Namespace) -> int:
    """Run the deterministic test-integrity check against the git diff."""
    cwd = Path(args.cwd).expanduser() if args.cwd else Path.cwd()
    base_ref = args.base or "HEAD"
    proc = subprocess.run(
        ["git", "diff", base_ref],
        cwd=cwd,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"git diff {base_ref} exited {proc.returncode}"
        print(f"herdr-flow check-tests: {detail}", file=sys.stderr)
        return EXIT_USAGE
    severity: TestIntegritySeverity = "required" if args.severity == "required" else "warn"
    report = analyze_test_integrity_diff(
        proc.stdout,
        severity=severity,
        justification_text=args.justification or "",
    )
    if args.json:
        print(json.dumps(report.to_document(), indent=1, ensure_ascii=False))
    else:
        print(render_test_integrity_report(report))
    return EXIT_OK if report.passed else 1


def cmd_precheck(args: argparse.Namespace) -> int:
    """Run the repo's deterministic pre-review checks on the current diff."""
    config = load_config(args.config)
    repo = resolve_flow(config, args.repo, args.state_dir)
    verify_cfg = verify_config_for(config, repo)
    checks = pre_review_checks_for(config, repo)
    if not checks:
        print(f"{args.repo}: no pre_review_checks configured")
        return EXIT_OK
    if args.dry_run:
        for check in checks:
            print(
                f"{check.name} ({check.mode}, {check.kind}, timeout {check.timeout_s:g}s): "
                f"{shlex.join(check.cmd)}"
            )
        return EXIT_OK
    state = RepoState(args.state_dir, args.repo)
    cwd = args.cwd or flow_cwd(state, repo)
    diff_hash = candidate_hash(cwd)
    was_held = state.precheck_hold_file.exists()
    outcome = _apply_precheck(
        checks,
        cwd,
        diff_hash,
        state,
        current=state.round(),
        verify_cfg=verify_cfg,
        base_commit=precheck_base(config, repo, state, cwd),
    )
    if was_held and not outcome.needs_human:  # nothing left for the human: the watcher takes over
        state.processed_file.unlink(missing_ok=True)
    for result in outcome.results:
        if result in outcome.pre_existing:
            status = "fail (the base fails too)"
        elif result in outcome.blocking_failures:
            status = "fail"
        elif result in outcome.warnings:
            status = "warn"
        else:
            status = "ok"
        print(f"{result.check.name}: {status}")
    if not outcome.passed:
        names = ", ".join(result.check.name for result in outcome.blocking_failures)
        finding = precheck_report(state, diff_hash, outcome)
        print(
            f"{args.repo}: precheck failed for diff {diff_hash}: {names} (finding: {finding})",
            file=sys.stderr,
        )
        return EXIT_GATE
    print(f"{args.repo}: precheck passed for diff {diff_hash}")
    return EXIT_OK


def candidate_paths(cwd: str) -> list[str] | None:
    """Paths the uncommitted candidate touches (tracked changes and untracked, not ignored)."""
    names: list[str] = []
    for args in (
        ["diff", "--name-only", "--no-renames", "-z", "HEAD"],
        ["ls-files", "--others", "--exclude-standard", "-z"],
    ):
        proc = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
        if proc.returncode != 0 and args[0] != "diff":  # `diff HEAD` fails before a first commit
            return None
        names += [name for name in proc.stdout.split("\0") if name]
    return sorted(set(names))


def reviewed_paths(state: RepoState, repo: dict, diff_hash: str) -> list[str] | None:
    """The candidate's paths, or ``None`` when it is not the diff the verdict names."""
    try:
        cwd = flow_cwd(state, repo)
        if candidate_hash(cwd) != diff_hash:
            return None
    except FlowError:
        return None
    return candidate_paths(cwd)


def change_of(state: RepoState, repo: dict, diff_hash: str) -> Change | None:
    """What the reviewed candidate touches, or ``None`` when it is not known."""
    paths = reviewed_paths(state, repo, diff_hash)
    return None if paths is None else classify(paths)


def read_tests_output(source: str | None) -> str | None:
    """The tail of a test runner's output: a file, or ``-`` for stdin."""
    if source is None:
        return None
    if source == "-":
        return sys.stdin.read()[-MAX_OUTPUT_CHARS:]
    try:
        with Path(source).open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - MAX_OUTPUT_CHARS))
            return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return None


def require_tests(args: argparse.Namespace, state: RepoState, repo: dict) -> str:
    """Back a ``pass`` with a test run (profile ``"tests": "required"``); returns the verdict."""
    change = change_of(state, repo, args.diff_hash) or Change(code=True, tests=False)
    output = read_tests_output(args.tests_output)
    executed = executed_count(output) if output is not None else None
    outcome = judge_tests(change, executed, state.test_baseline())
    state.record_event(args.role, "tests", outcome.result, state.round())
    if outcome.ok:
        if executed:
            state.raise_test_baseline(executed)
        print(f"{args.repo}: tests: {outcome.reason}")
        return "pass"
    state.ensure()
    path = state.inbox / f"{args.role}-tests-{args.diff_hash}.md"
    path.write_text(
        f"<!-- herdr-flow role={args.role} diff={args.diff_hash} -->\n"
        f"blocker: el gate {args.role} no puede aprobar este diff sin tests: {outcome.reason}. "
        "Corré la suite completa y, si hace falta, agregá o restaurá tests.\n",
        encoding="utf-8",
    )
    print(f"{args.repo}: {args.role} pass -> fail: {outcome.reason}", file=sys.stderr)
    return "fail"


def warn_untested(args: argparse.Namespace, state: RepoState, repo: dict) -> None:
    """Profile ``"tests": "warn"``: code without tests is a minor finding, never a failure."""
    change = change_of(state, repo, args.diff_hash)
    message = untested_warning(change) if change is not None else None
    if message is None:
        return
    state.ensure()
    # Named so that it does not mask the "marked fail without findings" fallback of the cycle.
    path = state.inbox / f"warn-untested-{args.diff_hash}.md"
    path.write_text(
        f"<!-- herdr-flow role={args.role} diff={args.diff_hash} -->\nminor: {message}\n",
        encoding="utf-8",
    )
    state.record_event(args.role, "tests", "issue", state.round())
    print(f"{args.repo}: {message}", file=sys.stderr)


def warn_out_of_scope(args: argparse.Namespace, state: RepoState, repo: dict) -> None:
    """Profile ``"scope": "warn"``: a path outside the task's touches is a minor finding.

    A flow whose task declares no touches is exempt, and nothing is said about a candidate
    that is no longer the reviewed diff.
    """
    touches = parse_touches(state.task())
    paths = reviewed_paths(state, repo, args.diff_hash) if touches else None
    if paths is None:
        return
    message = scope_warning(out_of_scope(paths, touches))
    state.record_event(args.role, "scope", "ok" if message is None else "issue", state.round())
    if message is None:
        return
    state.ensure()
    # Named like `warn-untested-`, for the same reason.
    path = state.inbox / f"warn-scope-{args.diff_hash}.md"
    path.write_text(
        f"<!-- herdr-flow role={args.role} diff={args.diff_hash} -->\nminor: {message}\n",
        encoding="utf-8",
    )
    print(f"{args.repo}: {message}", file=sys.stderr)


def cmd_verdict(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    repo = resolve_flow(config, args.repo, args.state_dir)
    if args.role not in repo["gates"]:
        raise FlowError(f"repo {args.repo!r}: unknown gate {args.role!r}")
    if not re.fullmatch(r"[0-9a-f]{16}", args.diff_hash):
        raise FlowError(f"diff hash must be 16 hex chars, got {args.diff_hash!r}")
    state = RepoState(args.state_dir, args.repo)
    state.verdict_dir.mkdir(parents=True, exist_ok=True)
    verdict = "pass" if args.passed else "fail"
    profile = gate_profiles(config).get(args.role) or {}
    mode = profile.get("tests")
    if mode == "required" and args.passed:
        verdict = require_tests(args, state, repo)
    elif mode == "warn":
        warn_untested(args, state, repo)
    if profile.get("scope") == "warn":
        warn_out_of_scope(args, state, repo)
    if getattr(args, "spec_unmet", 0) > 0:
        verdict = require_spec(args, state, verdict)
    (state.verdict_dir / f"{args.role}.{args.diff_hash}").write_text(
        verdict + "\n", encoding="utf-8"
    )
    state.record_event(args.role, "verdict", verdict, state.round())
    print(f"{args.repo}: {args.role} -> {verdict} @ {args.diff_hash}")
    return EXIT_OK


def require_spec(args: argparse.Namespace, state: RepoState, verdict: str) -> str:
    """Strict spec rule: a verdict reporting unmet or unverifiable criteria cannot pass."""
    count: int = args.spec_unmet
    noun = "criterion" if count == 1 else "criteria"
    state.ensure()
    path = state.inbox / f"{args.role}-spec-{args.diff_hash}.md"
    path.write_text(
        f"<!-- herdr-flow role={args.role} diff={args.diff_hash} -->\n"
        f"blocker: spec check: the gate {args.role} found {count} acceptance {noun} "
        f"unmet or unverifiable (--spec-unmet {count}). Satisfy every acceptance criterion "
        f"of the task ({state.task_file}) and show the evidence.\n",
        encoding="utf-8",
    )
    if verdict == "pass":
        print(
            f"{args.repo}: {args.role} pass -> fail: spec check, {count} acceptance {noun} "
            "unmet or unverifiable",
            file=sys.stderr,
        )
        return "fail"
    return verdict


def _non_negative(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        msg = f"must be a whole number, got {raw!r}"
        raise argparse.ArgumentTypeError(msg) from None
    if value < 0:
        msg = f"must be 0 or more, got {value}"
        raise argparse.ArgumentTypeError(msg)
    return value


def cmd_tests_baseline(args: argparse.Namespace) -> int:
    """Record how many tests the base (main, or the merge-base) runs, from a runner's output."""
    config = load_config(args.config)
    resolve_flow(config, args.repo, args.state_dir)
    output = read_tests_output(args.tests_output)
    count = executed_count(output) if output is not None else None
    if not count:
        print(
            f"herdr-flow: {args.repo}: no encuentro cuántos tests ejecutó esa salida "
            "(o ejecutó 0); la base no se guardó",
            file=sys.stderr,
        )
        return EXIT_USAGE
    RepoState(args.state_dir, args.repo).save_test_baseline(count)
    print(f"{args.repo}: base de tests = {count}")
    return EXIT_OK


def cmd_gate(args: argparse.Namespace) -> int:
    """Pre-commit: 0 only if every gate passed this exact diff and nothing is pending."""
    config = load_config(args.config)
    repo = resolve_flow(config, args.repo, args.state_dir)
    state = RepoState(args.state_dir, args.repo)
    cwd = args.cwd or os.getcwd()
    diff_hash = candidate_hash(cwd)
    verdicts = verdicts_for(state, list(repo["gates"]), diff_hash)
    missing = [role for role, v in verdicts.items() if v is None]
    failed = [role for role, v in verdicts.items() if v not in (None, "pass")]
    pending = state.pending()
    if missing or failed or pending:
        print(
            f"herdr-flow gate: commit bloqueado ({args.repo}, diff {diff_hash}). "
            f"sin review: {', '.join(missing) or '-'}; fail: {', '.join(failed) or '-'}; "
            f"hallazgos pendientes: {len(pending)}. La review corre sola (watcher); "
            "esperá el OK.",
            file=sys.stderr,
        )
        return EXIT_GATE
    print(f"herdr-flow gate: ok, diff {diff_hash} aprobado por {', '.join(repo['gates'])}")
    return EXIT_OK


# --------------------------------------------------------------------------- #
# per-flow wiring: cwd, hook, watcher
# --------------------------------------------------------------------------- #

HOOK_MARK = "# herdr-flow-gate"
HOOK_BODY = f"""#!/bin/sh
{HOOK_MARK} (instalado por herdr-flow arm; no hace nada fuera de un flow)
key_file="$(git rev-parse --git-dir)/herdr-flow-key"
[ -f "$key_file" ] || exit 0
exec herdr-flow gate "$(cat "$key_file")"
"""


def git_out(cwd: str, *args: str) -> str:
    proc = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def install_hook(cwd: str) -> str:
    """Install the local pre-commit gate. Never commit it, never clobber a foreign hook."""
    hooks_path = git_out(cwd, "config", "--get", "core.hooksPath")
    if hooks_path and ".husky" in hooks_path:
        target = Path(cwd) / ".husky" / "pre-commit"
        body = HOOK_BODY.replace("#!/bin/sh\n", "")  # husky runs it with sh
    elif hooks_path:
        base = Path(hooks_path) if os.path.isabs(hooks_path) else Path(cwd) / hooks_path
        target = base / "pre-commit"
        body = HOOK_BODY
    else:
        target = Path(cwd) / git_out(cwd, "rev-parse", "--git-path", "hooks/pre-commit")
        body = HOOK_BODY
    body = body.replace("exec herdr-flow ", f"exec {Path(sys.argv[0]).resolve()} ")
    target = target.resolve() if target.exists() else target
    if target.exists() and HOOK_MARK not in target.read_text(encoding="utf-8", errors="replace"):
        return f"hook NO instalado: {target} ya existe y no es de herdr-flow"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    target.chmod(0o755)
    top = Path(git_out(cwd, "rev-parse", "--show-toplevel") or cwd).resolve()
    try:
        rel = target.resolve().relative_to(top)
    except ValueError:
        return f"hook {target}"
    if rel.parts and rel.parts[0] == ".git":
        return f"hook {target}"
    exclude = Path(cwd) / git_out(cwd, "rev-parse", "--git-path", "info/exclude")
    exclude.parent.mkdir(parents=True, exist_ok=True)
    lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
    entry = f"/{rel.as_posix()}"
    if entry not in lines:
        with exclude.open("a", encoding="utf-8") as fh:
            fh.write(f"{entry}\n")
    return f"hook {target} (excluido en {exclude})"


# --------------------------------------------------------------------------- #
# delivery: base branch, commit key, PR, late findings -> issues
# --------------------------------------------------------------------------- #

KEY_RE = re.compile(r"(?i)(?<![A-Za-z0-9])([a-z][a-z0-9]+)-(\d+)")
FINDING_HEADER = re.compile(r"<!-- herdr-flow role=(\S+) diff=(\S+) -->")


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def repo_entry(config: dict, repo: dict) -> dict:
    return (config.get("repos") or {}).get(repo["base"], {})


def default_base(cwd: str) -> str:
    ref = git_out(cwd, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return ref.split("/", 1)[1] if "/" in ref else (ref or "main")


def commit_key(config: dict, repo: dict, branch: str) -> str | None:
    """ACME-45 from 'acme-45-login' (or from '#45' with commit_key_prefix)."""
    prefix = (repo_entry(config, repo).get("commit_key_prefix") or "").upper()
    if not prefix:  # sin prefijo configurado, 'feat/answer-2' no es una key: que la deduzca
        return None
    for match in KEY_RE.finditer(branch or ""):
        if not prefix or match.group(1).upper() == prefix:
            return f"{match.group(1).upper()}-{match.group(2)}"
    if prefix and repo.get("instance", "").isdigit():
        return f"{prefix}-{repo['instance']}"
    return None


def flow_dir(state: RepoState, repo: dict) -> str:
    """A checkout gh/git can run in: the flow worktree, else the main checkout."""
    cwd = read_text(state.cwd_file)
    if cwd and Path(cwd).is_dir():
        return cwd
    return repo.get("path") or os.getcwd()


def gh_json(cwd: str, *args: str) -> dict | None:
    proc = subprocess.run(["gh", *args], cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        return None
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None


def sync_flow_branch(state: RepoState) -> str:
    """Track the branch the flow checkout is on now (stacked delivery moves it).

    When it changed, the remembered PR belongs to the old branch: forget it so
    flow_pr rediscovers the PR of the new top of the stack.
    """
    recorded = read_text(state.branch_file)
    cwd = read_text(state.cwd_file)
    if not cwd or not Path(cwd).is_dir():
        return recorded
    current = git_out(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    if not current or current == "HEAD" or current == recorded:
        return recorded
    state.branch_file.write_text(current + "\n", encoding="utf-8")
    state.pr_file.unlink(missing_ok=True)
    return current


def flow_pr(state: RepoState, repo: dict) -> dict | None:
    """{'url','state'} of this flow's PR; discovers it by branch and remembers the URL."""
    where = flow_dir(state, repo)
    target = read_text(state.pr_file) or read_text(state.branch_file)
    if not target:
        return None
    info = gh_json(where, "pr", "view", target, "--json", "url,state")
    if info and info.get("url") and not state.pr_file.exists():
        state.pr_file.write_text(info["url"] + "\n", encoding="utf-8")
    return info


def current_hash_or_none(state: RepoState, repo: dict, index_dir: Path | None = None) -> str | None:
    cwd = read_text(state.cwd_file)
    if not cwd or not Path(cwd).is_dir():
        return None
    try:
        return candidate_hash(cwd, index_dir) if has_candidate(cwd, index_dir) else None
    except FlowError:
        return None


def create_issue(
    state: RepoState, repo: dict, path: Path, role: str, diff_hash: str, pr_url: str
) -> str:
    text = path.read_text(encoding="utf-8")
    body = FINDING_HEADER.sub("", text).strip()
    sev = re.search(r"(?i)\b(blocker|major|minor)\b", body)
    loc = re.search(r"[\w./-]+\.\w+:\d+(?:-\d+)?", body)
    first = re.sub(r"[*`#]", "", body.splitlines()[0] if body else "hallazgo").strip()
    title = f"[review tardía · {role}] {first[:90]}"
    issue = "\n".join(
        [
            "Hallazgo tardío de la review automática de herdr-flow: llegó después de que el PR se mergeó.",
            "",
            f"- **Rol del reviewer:** {role}",
            f"- **Severidad:** {sev.group(1).lower() if sev else 'sin indicar'}",
            f"- **Archivo:línea:** {loc.group(0) if loc else 'sin indicar'}",
            f"- **PR:** {pr_url}",
            f"- **Diff revisado:** `{diff_hash}` · flow `{repo['name']}`",
            "",
            "### Hallazgo",
            "",
            body,
        ]
    )
    proc = subprocess.run(
        ["gh", "issue", "create", "--title", title, "--body", issue],
        cwd=flow_dir(state, repo),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise HerdrError(f"gh issue create falló: {(proc.stderr or proc.stdout).strip()}")
    url = proc.stdout.strip().splitlines()[-1]
    with state.issues_file.open("a", encoding="utf-8") as fh:
        fh.write(f"{url} {path.name}\n")
    target = state.archive / "issues"
    target.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(target / path.name))
    return url


def route_late(
    state: RepoState,
    repo: dict,
    only: list[Path] | None = None,
    all_pending: bool = False,
    index_dir: Path | None = None,
) -> list[str]:
    """Late finding (hash != current diff): PR open -> stays for the next drain;
    PR merged -> GitHub issue, never sent to the developer."""
    files = only if only is not None else state.pending()
    current = current_hash_or_none(state, repo, index_dir)
    late = []
    for path in files:
        match = FINDING_HEADER.search(path.read_text(encoding="utf-8"))
        if not match or match.group(2) == "-":
            if all_pending and match:
                late.append((path, match.group(1), "-"))
            continue
        if all_pending or match.group(2) != current:
            late.append((path, match.group(1), match.group(2)))
    if not late:
        return []
    pr = flow_pr(state, repo)
    if not pr:
        return [f"{len(late)} hallazgo(s) tardío(s) sin PR: quedan en la bandeja"]
    if pr.get("state") != "MERGED":
        return [
            f"{len(late)} hallazgo(s) tardío(s), PR {pr['url']} {pr.get('state')}: "
            "entran en el próximo drain"
        ]
    out = []
    for path, role, diff_hash in late:
        out.append(
            f"PR mergeado: issue {create_issue(state, repo, path, role, diff_hash, pr['url'])}"
        )
    return out


DEFAULT_STACK_THRESHOLD = 400
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
LOCKFILES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lockb",
    "poetry.lock",
    "Cargo.lock",
    "go.sum",
    "composer.lock",
    "Gemfile.lock",
    "uv.lock",
}
PART_RE = re.compile(r"^(.*)-part(\d+)$")
STACKED_MARKER = "Entregalo como stacked PRs"


def diff_lines(cwd: str, index_dir: Path | None = None) -> int:
    """Authored changed lines (additions + deletions) of the candidate vs HEAD.

    Same tree the gates approved (untracked files included); lockfiles and
    binaries do not count: they do not make a human review harder.
    """
    tree, head = candidate_tree(cwd, index_dir)
    out = git_out(cwd, "diff-tree", "-r", "--numstat", head or EMPTY_TREE, tree)
    total = 0
    for row in out.splitlines():
        added, deleted, path = (row.split("\t", 2) + ["", "", ""])[:3]
        if added == "-" or Path(path).name in LOCKFILES:
            continue
        total += int(added) + int(deleted)
    return total


def stack_threshold(config: dict, repo: dict) -> int:
    """Changed lines above which delivery becomes stacked PRs; 0 disables it."""
    defaults = config.get("defaults") or {}
    value = repo_entry(config, repo).get(
        "stack_threshold_lines", defaults.get("stack_threshold_lines", DEFAULT_STACK_THRESHOLD)
    )
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise FlowError(f"repo {repo['base']!r}: 'stack_threshold_lines' must be an integer >= 0")
    return value


def stacked_delivery_steps(
    branch: str, base: str, pr: dict | None, msg: str, diff_hash: str, size: int, threshold: int
) -> list[str]:
    """Split one approved diff into a chain of PRs, each based on the previous branch.

    Slice 1 lands on the current branch (opens its PR or extends the open one);
    the next slices go to new `<stem>-partN` branches stacked on top. The working
    tree is never touched: commits stage subsets of it, so the approved hash holds
    and the pre-commit gate keeps passing.
    """
    match = PART_RE.match(branch)
    stem, index = (match.group(1), int(match.group(2))) if match else (branch, 1)
    nxt, after = f"{stem}-part{index + 1}", f"{stem}-part{index + 2}"
    slices = -(-size // threshold)
    if pr and pr.get("state") == "OPEN":
        first = _harness().render("flow.stacked_first_open", branch=branch, url=pr["url"])
    else:
        first = _harness().render("flow.stacked_first_new", base=base, branch=branch)
    return (
        _harness()
        .render(
            "flow.stacked_delivery",
            diff_hash=diff_hash,
            size=str(size),
            threshold=str(threshold),
            marker=STACKED_MARKER,
            slices=str(slices),
            msg=msg,
            branch=branch,
            first=first,
            next=nxt,
            after=after,
        )
        .split("\n")
    )


def _read_verify_summary(state: RepoState, diff_hash: str) -> VerificationSummary | None:
    path = state.root / f"verify_summary.{diff_hash}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, UnicodeError, json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    raw_diff_hash = data.get("diff_hash")
    raw_checks = data.get("checks")
    raw_artifacts = data.get("artifacts")
    feature_map = data.get("feature_map")
    if (
        not isinstance(raw_diff_hash, str)
        or raw_diff_hash != diff_hash
        or not isinstance(raw_checks, list)
        or not isinstance(raw_artifacts, list)
        or (feature_map is not None and not isinstance(feature_map, str))
    ):
        return None
    checks: list[tuple[str, str]] = []
    for item in raw_checks:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not isinstance(item[0], str)
            or not isinstance(item[1], str)
        ):
            return None
        checks.append((item[0], item[1]))
    if not all(isinstance(item, str) for item in raw_artifacts):
        return None
    return VerificationSummary(
        diff_hash=raw_diff_hash,
        checks=tuple(checks),
        artifacts=tuple(raw_artifacts),
        feature_map=feature_map,
    )


def delivery_prompt(
    config: dict, repo: dict, state: RepoState, diff_hash: str, index_dir: Path | None = None
) -> str:
    cwd = flow_dir(state, repo)
    branch = read_text(state.branch_file) or git_out(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    base = (
        read_text(state.base_file)
        or repo_entry(config, repo).get("base_branch")
        or default_base(cwd)
    )
    key = commit_key(config, repo, branch)
    pr = flow_pr(state, repo)
    msg = (
        _harness().render("flow.commit_msg_key", commit_key=key)
        if key
        else _harness().render("flow.commit_msg_infer")
    )
    threshold = stack_threshold(config, repo)
    size = diff_lines(cwd, index_dir) if threshold else 0
    if threshold and size > threshold:
        prompt = "\n".join(
            stacked_delivery_steps(branch, base, pr, msg, diff_hash, size, threshold)
        )
    else:
        if pr and pr.get("state") == "OPEN":
            pr_step = _harness().render("flow.pr_open", url=pr["url"])
        else:
            pr_step = _harness().render(
                "flow.pr_new", base=base, branch=branch, diff_hash=diff_hash
            )
        prompt = _harness().render(
            "flow.delivery",
            repo=repo["name"],
            diff_hash=diff_hash,
            msg=msg,
            branch=branch,
            pr_step=pr_step,
        )
    prompt = prompt.rstrip("\n") + "\n\n" + _pr_review_guide(state, cwd)
    summary = _read_verify_summary(state, diff_hash)
    if summary is None:
        return prompt
    return (
        prompt.rstrip("\n")
        + "\n\n"
        + format_verification_section(summary, redact_fn=lambda text: _redact_flow_text(text, cwd))
    )


def _pr_review_guide(state: RepoState, cwd: str) -> str:
    """The human-review block the developer puts in the PR body, with the notes if any."""
    notes = _implementation_notes(state, cwd)
    notes_block = ""
    if notes is not None:
        notes_block = (
            "\nLas notas de implementación registradas en "
            f"{state.implementation_notes_file} son estas; pasalas a "
            "'Decisions & departures':\n\n" + notes + "\n"
        )
    return _harness().render("flow.pr_review_guide", notes_block=notes_block).rstrip("\n") + "\n"


def delivery_issue_for(
    config: dict, repo: dict, state: RepoState, pr: dict
) -> DeliveryIssue | None:
    """Apply the delivery rules to a PR `flow_pr` found (reads its title only when needed)."""
    key = commit_key(config, repo, read_text(state.branch_file) or "")
    url = pr.get("url") or ""
    pr_state = pr.get("state") or ""
    title = None
    if key and pr_state == "OPEN":
        info = gh_json(flow_dir(state, repo), "pr", "view", url, "--json", "title")
        title = info.get("title") if info else None
    return check_delivery(
        repo["name"], ObservedPr(url, pr_state, title), key, state.accepted_delivery()
    )


def record_worktree(state: RepoState, repo: dict) -> None:
    """On close, journal whether ``git status --porcelain`` is clean (unknown records nothing)."""
    proc = subprocess.run(
        ["git", "-C", flow_dir(state, repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        state.record_event(
            "flow", "worktree", "fail" if proc.stdout.strip() else "ok", state.round()
        )


def check_awaited_delivery(config: dict, repo: dict, state: RepoState, log) -> None:
    """The flow asked for a delivery: accept the PR only if it is OPEN and carries the key."""
    sync_flow_branch(state)
    pr = flow_pr(state, repo)
    if pr:
        settle_delivery(config, repo, state, pr, log)


def settle_delivery(config: dict, repo: dict, state: RepoState, pr: dict, log) -> None:
    """Accept `pr` as the delivery, or keep the flow awaiting with the reason recorded.

    The awaiting marker stays while there is an issue, so the watcher re-checks the PR
    every cycle and accepts it once it is fixed.
    """
    issue = delivery_issue_for(config, repo, state, pr)
    if issue is None:
        state.awaiting_file.unlink(missing_ok=True)
        state.clear_delivery_issue()
        log(f"entrega: PR {pr.get('url')} estado={pr.get('state')}")
        state.record_event("flow", "delivery", "accepted", state.round())
        record_worktree(state, repo)
        return
    state.awaiting_file.write_text("1\n")
    if state.save_delivery_issue(issue.message):
        state.record_event("flow", "delivery", "issue", state.round())
        log(f"entrega bloqueada ({issue.code}): {issue.message}")
        if issue.notify:
            try:
                HERDR.notify(f"herdr-flow: {repo['name']} entrega bloqueada", issue.message)
            except HerdrError as exc:
                log(f"no pude notificar la entrega bloqueada: {exc}")


def cmd_accept_delivery(args: argparse.Namespace) -> int:
    """The owner confirms the PR the flow found (e.g. one they merged themselves)."""
    config = load_config(args.config)
    resolve_flow(config, args.repo, args.state_dir)
    state = RepoState(args.state_dir, args.repo)
    url = state.pr_url()
    if not url:
        raise FlowError(
            f"{args.repo}: no PR is known yet, nothing to accept. Wait until the developer "
            "opens it (herdr-flow wait <key> --until pr)."
        )
    if state.delivery_issue() is None and not state.awaiting_pr():
        raise FlowError(
            f"{args.repo}: no delivery is pending for {url}, nothing to accept. "
            "accept-delivery only confirms a PR the flow refused (see herdr-flow wait <key>)."
        )
    state.accept_delivery(url)
    state.record_event("owner", "accept-delivery", "accepted")
    print(f"{args.repo}: entrega aceptada, PR {url}")
    return EXIT_OK


def unit_name(key: str) -> str:
    return "herdr-flow-watch-" + re.sub(r"[^A-Za-z0-9]+", "-", key).strip("-")


def record_flow(
    state_dir: Path, key: str, cwd: str, base: str | None = None, task: str | None = None
) -> None:
    """Remember where this flow lives, install its gate, start its watcher.

    Re-arming starts a new task: the contract is sent again and the stored task is
    replaced (or cleared when this arm has none).
    """
    state = RepoState(state_dir, key)
    state.ensure()
    state.cwd_file.write_text(cwd + "\n", encoding="utf-8")
    state.contract_file.unlink(missing_ok=True)
    state.implementation_notes_file.unlink(missing_ok=True)
    state.save_task(task)
    branch = git_out(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    if branch:
        state.branch_file.write_text(branch + "\n", encoding="utf-8")
    if base:
        state.base_file.write_text(base + "\n", encoding="utf-8")
    else:
        state.base_file.unlink(missing_ok=True)
    state.pr_file.unlink(missing_ok=True)
    gitdir = git_out(cwd, "rev-parse", "--absolute-git-dir")
    if gitdir:
        (Path(gitdir) / "herdr-flow-key").write_text(key + "\n", encoding="utf-8")
    print(f"  - gate: {install_hook(cwd)}")
    print(f"  - watcher: {start_watcher(state_dir, key)}")


def start_watcher(state_dir: Path, key: str) -> str:
    unit = unit_name(key)
    subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True, text=True)
    subprocess.run(["systemctl", "--user", "reset-failed", unit], capture_output=True, text=True)
    me = str(Path(sys.argv[0]).resolve())
    home = Path.home()
    path = f"{home}/.local/bin:{home}/bin:{os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')}"
    env = [f"--setenv=PATH={path}"]
    for name, value in os.environ.items():
        if name in ("HERDR_SESSION", "HERDR_SOCKET", "HERDR_SOCKET_PATH"):
            env.append(f"--setenv={name}={value}")
    proc = subprocess.run(
        [
            "systemd-run",
            "--user",
            f"--unit={unit}",
            "--collect",
            "--quiet",
            "--property=Restart=on-failure",
            "--property=RestartSec=10",
            *env,
            sys.executable,
            me,
            "--state-dir",
            str(state_dir),
            "watch",
            key,
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return f"FALLO systemd-run: {(proc.stderr or proc.stdout).strip()}"
    return f"systemd --user {unit} (log: {RepoState(state_dir, key).watch_log})"


def stop_watcher(key: str) -> None:
    subprocess.run(["systemctl", "--user", "stop", unit_name(key)], capture_output=True, text=True)


FINISHED = ("idle", "done")


def cmd_watch(args: argparse.Namespace) -> int:
    """Per-flow loop: worker finished + unreviewed diff -> review -> drain or OK."""
    config = load_config(args.config)
    repo = resolve_flow(config, args.repo, args.state_dir)
    state = RepoState(args.state_dir, args.repo)
    state.ensure()
    roles = list(repo["gates"])
    profiles = gate_profiles(config)
    defaults = config.get("defaults") or {}
    debounce = int(defaults.get("watch_debounce_s", 20))
    poll = int(defaults.get("watch_poll_s", 5))

    def log(msg: str) -> None:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with state.watch_log.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {msg}\n")

    def tell_worker(text: str) -> None:
        outcome = HERDR.prompt_agent(repo["worker"], text, repo["timeout_ms"])
        log(f"worker <- {text[:80]!r} rc={outcome.returncode}")

    index_dir = state.root / "index-cache"  # stat-cached index: cheap polling
    onboarding = DeveloperOnboarding(state, _harness())
    sweep_scratch(state.root)
    log(f"watch start: worker={repo['worker']} gates={repo['gates']} debounce={debounce}s")
    missing_polls = 0
    worker_blocked_notified = False
    stable_since: float | None = None
    stable_key: tuple | None = None
    while True:
        time.sleep(poll)
        info = HERDR.agent_info(repo["worker"])
        if info is None:
            missing_polls += 1
            if missing_polls >= 6:
                log("worker no existe más: flow desarmado, watcher termina")
                return EXIT_OK
            continue
        missing_polls = 0
        status = info.effective_status
        awaiting = state.awaiting_file
        if status == "blocked" and not worker_blocked_notified:
            worker_blocked_notified = True
            what = "push/PR" if awaiting.exists() else "un comando"
            log(f"developer bloqueado esperando confirmación humana ({what}): aviso")
            HERDR.notify(
                f"herdr-flow: {repo['name']} developer en pausa",
                f"El developer pide confirmación ({what}) en su panel.",
            )
        elif status != "blocked":
            worker_blocked_notified = False
        if status not in FINISHED:
            stable_since, stable_key = None, None
            continue
        if awaiting.exists():
            check_awaited_delivery(config, repo, state, log)
        first = onboarding.claim_first_message(developer_contract(args.repo))
        if first is not None:
            tell_worker(_with_notes_instruction(first, state))
            continue
        try:
            cwd = flow_cwd(state, repo)
            if not has_candidate(cwd, index_dir):
                stable_since, stable_key = None, None
                if state.pending():
                    handle_idle_pending(args, repo, state, log, index_dir)
                continue
            diff_hash = candidate_hash(cwd, index_dir)
        except FlowError as exc:
            log(f"error leyendo diff: {exc}")
            continue
        if diff_hash == state.processed_hash():
            continue
        key = (diff_hash, info.completion_seq)
        if key != stable_key:
            stable_key, stable_since = key, time.monotonic()
            continue
        if time.monotonic() - stable_since < debounce:  # pyright: ignore[reportOperatorIssue]
            continue

        handle = state.lock_on(state.cycle_lock_file)
        if handle is None:
            log("otro ciclo en curso, salteo")
            continue
        try:
            run_cycle(
                args, repo, state, roles, profiles, cwd, diff_hash, log, tell_worker, index_dir
            )
        except (FlowError, HerdrError) as exc:
            log(f"ciclo con error: {exc}")
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
            handle.close()
        stable_since, stable_key = None, None


def handle_idle_pending(args, repo, state, log, index_dir: Path | None = None) -> None:
    """Clean worktree but findings waiting: late ones go to an issue (PR merged)
    or to a correction drain (PR open)."""
    handle = state.lock_on(state.cycle_lock_file)
    if handle is None:
        return
    try:
        for line in route_late(state, repo, index_dir=index_dir):
            log(f"tardío: {line}")
        if not state.pending():
            return
        pr = flow_pr(state, repo)
        if pr and pr.get("state") == "OPEN":
            rc = cmd_drain(
                argparse.Namespace(
                    config=args.config, state_dir=args.state_dir, repo=args.repo, dry_run=False
                )
            )
            log(f"drain de hallazgos tardíos (PR abierto) rc={rc}")
    except (FlowError, HerdrError) as exc:
        log(f"tardíos con error: {exc}")
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def deliver(
    args, repo, state, diff_hash, log, tell_worker, preface: str = "", index_dir: Path | None = None
) -> None:
    config = load_config(args.config)
    sync_flow_branch(state)
    text = delivery_prompt(config, repo, state, diff_hash, index_dir)
    tell_worker((preface + "\n\n" if preface else "") + text)
    pr = flow_pr(state, repo)
    stacked = STACKED_MARKER in text  # the developer ends on a new branch: follow it
    if not pr or stacked:
        state.awaiting_file.write_text("1\n")
        state.record_event("flow", "delivery", "asked", state.round())
        log(
            f"entrega: PR {pr.get('url') if pr else 'todavía no (lo sigo esperando)'} "
            f"estado={pr.get('state') if pr else '-'}"
        )
        return
    # The PR already exists: it gets the same delivery checks as one found later.
    settle_delivery(config, repo, state, pr, log)


def _agent_status(name: str) -> str | None:
    info = HERDR.agent_info(name)
    return info.agent_status if info else None


def run_cycle(
    args,
    repo,
    state,
    roles,
    profiles,
    cwd,
    diff_hash,
    log,
    tell_worker,
    index_dir: Path | None = None,
) -> None:
    current = state.round()
    started = time.monotonic()
    log(f"review diff={diff_hash} ronda={current}/{repo['max_rounds']}")
    config_path = getattr(args, "config", None)
    if config_path:
        config = load_config(config_path)
        checks = pre_review_checks_for(config, repo)
        if checks:
            run = _run_prechecks(checks, cwd, state, precheck_base(config, repo, state, cwd))
            # Like the gates below: a result on a tree that moved meanwhile is about no diff.
            if candidate_hash(cwd, index_dir) != diff_hash:
                log("el diff cambió durante el precheck: se descarta y se re-revisa")
                return
            outcome = _record_precheck(
                run,
                cwd,
                diff_hash,
                state,
                current=current,
                verify_cfg=verify_config_for(config, repo),
            )
            if outcome.needs_human:
                log("precheck falla igual en la base: no gasto una ronda, aviso al humano")
                state.processed_file.write_text(diff_hash + "\n")
                notify_precheck_hold(state, repo, outcome)
                return
            if not outcome.passed:
                names = ", ".join(result.check.name for result in outcome.blocking_failures)
                log(f"precheck falló ({names}): no se despiertan los gates, vuelve al developer")
                state.processed_file.write_text(diff_hash + "\n")
                rc = cmd_drain(
                    argparse.Namespace(
                        config=args.config, state_dir=args.state_dir, repo=args.repo, dry_run=False
                    )
                )
                log(f"drain rc={rc}")
                if rc == EXIT_CAP:
                    log("tope de rondas: el watcher no vuelve a mandar nada para este diff")
                return
            if outcome.warnings:
                log(f"precheck con {len(outcome.warnings)} aviso(s) no bloqueante(s)")
    briefs = [
        (role, build_brief(repo, role, current, profiles.get(role), cwd, diff_hash, state=state))
        for role in roles
    ]
    errors = prompt_gates(repo, briefs, parallel=True, state=state, round_number=current)
    for role, detail in errors:
        log(f"gate {role} falló: {detail}")
    stuck = [role for role in roles if _agent_status(repo["gates"][role]) == "blocked"]
    if stuck:
        state.processed_file.write_text(diff_hash + "\n")
        state.record_event("flow", "review", "blocked", current, duration_ms=elapsed_ms(started))
        log(f"gate(s) {stuck} bloqueados esperando a un humano: aviso y no sigo con este diff")
        HERDR.notify(
            f"herdr-flow: {repo['name']} gate bloqueado",
            f"{', '.join(stuck)} espera tu confirmación en su panel. "
            f"Diff {diff_hash} sin cerrar; si lo resolvés, el gate publica su veredicto.",
        )
        return
    if candidate_hash(cwd, index_dir) != diff_hash:
        log("el diff cambió durante la review: se descarta y se re-revisa")
        return
    state.processed_file.write_text(diff_hash + "\n")
    # Package change: record the reviewed round whatever the verdicts (the legacy script only
    # did on approval). `wait` needs it to tell a capped final round from a drain to it.
    state.set_reviewed_round(current)
    verdicts = verdicts_for(state, roles, diff_hash)
    state.record_event(
        "flow",
        "review",
        "pass" if all(v == "pass" for v in verdicts.values()) else "fail",
        current,
        duration_ms=elapsed_ms(started),
    )
    log(f"veredictos {verdicts} pendientes={len(state.pending())}")
    for role, verdict in verdicts.items():
        if verdict is None:
            path = state.inbox / f"{role}-noverdict-{diff_hash}.md"
            state.ensure()
            path.write_text(
                f"El gate {role} no publicó veredicto para el diff {diff_hash}; revisá su panel.\n"
            )
        elif verdict == "fail" and not any(p.name.startswith(role + "-") for p in state.pending()):
            (state.inbox / f"{role}-fail-{diff_hash}.md").write_text(
                f"El gate {role} marcó fail sin detallar hallazgos para el diff {diff_hash}.\n"
            )
    if all(v == "pass" for v in verdicts.values()) and not state.pending():
        log("aprobado: commit + push + PR")
        deliver(args, repo, state, diff_hash, log, tell_worker, index_dir=index_dir)
        return
    if all(v == "pass" for v in verdicts.values()):
        # Only minor findings: approved, but hand them over as information.
        files = state.pending()
        text = approved_findings_prompt(repo, current, files)
        archive_findings(state, files, current)
        log("aprobado con hallazgos menores: commit + push + PR")
        deliver(args, repo, state, diff_hash, log, tell_worker, preface=text, index_dir=index_dir)
        return
    rc = cmd_drain(
        argparse.Namespace(
            config=args.config, state_dir=args.state_dir, repo=args.repo, dry_run=False
        )
    )
    log(f"drain rc={rc}")
    if rc == EXIT_CAP:
        log(
            "tope de rondas: se notificó a Nicolas, el watcher no vuelve a mandar nada para este diff"
        )


def cmd_reset(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    repo = resolve_flow(config, args.repo, args.state_dir)
    state = RepoState(args.state_dir, args.repo)
    count, moved = reset_state(state)
    state.record_event("owner", "reset", "ok")
    suffix = f", {count} hallazgo(s) archivados en {moved}" if moved else ""
    print(f"{args.repo}: ronda 0/{repo['max_rounds']}{suffix}")
    return EXIT_OK


def cmd_purge(args: argparse.Namespace) -> int:
    """Delete pending findings for good. No archive: `reset` is the archiving path."""
    config = load_config(args.config)
    if args.repo and args.all:
        raise FlowError("purge: pasá un flow key o --all, no los dos")
    if args.repo:
        resolve_flow(config, args.repo, args.state_dir)  # a typo must not invent a flow key
        names = [args.repo]
    elif args.all:
        configured = sorted(config["repos"])
        names = configured + state_keys(args.state_dir, configured)
    else:
        raise FlowError("purge: falta el flow key o --all")

    plan = []
    for name in names:
        files = RepoState(args.state_dir, name).pending()
        if files:
            plan.append((name, files))
    if not plan:
        print(f"{args.repo}: nada pendiente" if args.repo else "nada pendiente")
        return EXIT_OK

    if args.dry_run or not args.yes:
        for name, files in plan:
            print(f"{name}: {len(files)} pendiente(s)")
            for path in files:
                print(f"  - {path.name}")
        print(f"total: {sum(len(files) for _, files in plan)} hallazgo(s)")
        if not args.dry_run:
            print("borrado permanente: repetí con --yes", file=sys.stderr)
            return EXIT_USAGE
        return EXIT_OK

    deleted = 0
    skipped: list[str] = []
    for name, _ in plan:
        state = RepoState(args.state_dir, name)
        handle = state.lock()
        if handle is None:
            skipped.append(name)
            print(f"{name}: otro drain tiene el lock; no se toca", file=sys.stderr)
            continue
        try:
            files = state.pending()  # re-read under the lock: drain may have consumed some
            for path in files:
                path.unlink()
            deleted += len(files)
            print(f"{name}: {len(files)} hallazgo(s) borrados")
        finally:
            handle.close()
    print(f"total: {deleted} hallazgo(s) borrados")
    return EXIT_LOCKED if skipped else EXIT_OK


# --------------------------------------------------------------------------- #
# cli
# --------------------------------------------------------------------------- #


def parse_key(key: str) -> dict:
    """Split a flow key into the repo, the raw branch and the slug used in agent names."""
    parsed = FlowKey.parse(key)
    return {
        "repo": parsed.repo,
        "branch_raw": parsed.branch_raw,
        "branch": parsed.branch,
        "instance": parsed.instance,
    }


def require_branch_key(config: dict, target: dict) -> None:
    """`arm` on a repo with a `commit_key_prefix` refuses a branch without that card key."""
    branch = target.get("branch")
    if not branch:
        return
    prefix = (repo_entry(config, target).get("commit_key_prefix") or "").strip().upper()
    if prefix and commit_key(config, target, branch) is None:
        raise FlowError(branch_key_message(target["base"], branch, prefix))


def split_key(key: str) -> tuple[str, str, str]:
    """A flow key is repo[@branch][#instance]; both parts are optional.

    The branch names the worktree, the instance names a second parallel flow over
    the same checkout. Either one makes the key's agent names distinct.
    """
    parsed = parse_key(key)
    return parsed["repo"], parsed["branch"], parsed["instance"]


def persisted_suffix(state_dir: Path | None, key: str) -> str | None:
    """The agent suffix `arm --agent-suffix` stored for this flow key, if any."""
    return RepoState(state_dir, key).agent_suffix() if state_dir is not None else None


def resolve_flow(
    config: dict, key: str, state_dir: Path | None = None, agent_suffix: str | None = None
) -> dict:
    """Repo config plus the per-flow agent names that flow key must use.

    The names carry `agent_suffix` when given, else the suffix persisted for the key
    under `state_dir`, else the key's own branch/instance suffix.
    """
    parsed = FlowKey.parse(key)
    base = parsed.repo
    repo = repo_config(config, base)
    gates = repo_gates(config, base)
    entry = config["repos"][base]
    if agent_suffix is None:
        agent_suffix = persisted_suffix(state_dir, key)
    agents = resolve_agents(parsed, repo["worker"], gates, agent_suffix)
    return {
        "name": key,
        "base": base,
        "branch": parsed.branch,
        "branch_raw": parsed.branch_raw,
        "instance": parsed.instance,
        "suffix": parsed.suffix,
        "worker": agents.worker,
        "gates": agents.gates_by_role(),
        "max_rounds": repo["max_rounds"],
        "timeout_ms": repo["timeout_ms"],
        "workspace": entry.get("workspace"),
        "layout": entry.get("layout"),
        "path": entry.get("path"),
    }


def flow_agents(config: dict, key: str, state_dir: Path | None = None) -> list[str]:
    """The exact agent names this flow key owns: worker plus gates, or one orchestrator.

    Agent names carry the key's suffix, so two parallel flows over the same checkout
    never share a pane and a teardown can never reach into its sibling.
    """
    parents = config.get("parents") or {}
    if key in parents:
        orchestrator = parents[key].get("orchestrator")
        if not orchestrator:
            raise FlowError(f"parent {key!r}: needs 'orchestrator'")
        return [orchestrator]
    flow = resolve_flow(config, key, state_dir)
    return [flow["worker"], *flow["gates"].values()]


def resolve_workspace(label: str) -> str:
    workspaces = HERDR.list_workspaces()
    for workspace in workspaces:
        if workspace.workspace_id == label:
            return label
    for workspace in workspaces:
        if workspace.label == label:
            return workspace.workspace_id
    known = ", ".join(sorted(str(w.label) for w in workspaces))
    raise FlowError(f"no workspace {label!r} (have: {known})")


def arm_target(
    config: dict, name: str, state_dir: Path | None = None, agent_suffix: str | None = None
) -> dict:
    """A repo arms developer+qa+review; a parent arms just the orchestrator."""
    parents = config.get("parents") or {}
    if name in parents:
        if agent_suffix is not None:
            raise FlowError(f"--agent-suffix applies to repo flows, not to parent {name!r}")
        parent = parents[name]
        layout = parent.get("layout")
        orchestrator = parent.get("orchestrator")
        if not layout or not orchestrator:
            raise FlowError(f"parent {name!r}: needs 'layout' and 'orchestrator'")
        return {
            "name": name,
            "workspace": parent["workspace"],
            "layout": layout,
            "agents": {"orquestador": orchestrator},
            "orchestrator": orchestrator,
        }

    flow = resolve_flow(config, name, state_dir, agent_suffix)
    if not flow["suffix"] and (not flow["workspace"] or not flow["layout"]):
        raise FlowError(f"repo {name!r}: needs 'workspace' and 'layout' to arm")
    agents = {"developer": flow["worker"]}
    agents.update(flow["gates"])
    return {
        "name": name,
        "workspace": flow["workspace"],
        "layout": flow["layout"],
        "agents": agents,
        "base": flow["base"],
        "branch": flow["branch_raw"],
        "path": flow["path"],
    }


def suffix_holder(config: dict, state_dir: Path, target: dict, suffix: str) -> str | None:
    """Another live flow key of the same repo whose persisted agent suffix is `suffix`.

    Same repo and same suffix means the very same agent names: arming would hijack
    that flow's agents, and its `down` would close ours. A dead holder is harmless.
    """
    if not state_dir.is_dir():
        return None
    for path in sorted(state_dir.iterdir()):
        name = path.name
        if not path.is_dir() or name == target["name"]:
            continue
        if FlowKey.parse(name).repo != target["base"]:
            continue
        if RepoState(state_dir, name).agent_suffix() != suffix:
            continue
        if any(HERDR.agent_exists(agent) for agent in target["agents"].values()):
            return name
    return None


def build_orchestrator_brief(config: dict, name: str) -> str:
    """The role contract for a parent orchestrator: it dispatches, it never codes."""
    parent = config["parents"][name]
    back_key, front_key = parent["back"], parent["front"]
    back = resolve_flow(config, back_key)
    front = resolve_flow(config, front_key)
    timeout = (config.get("defaults") or {}).get("timeout_ms", DEFAULT_TIMEOUT_MS)
    return _harness().render(
        "flow.orchestrator_brief",
        name=name,
        path=str(parent["path"]),
        back_key=back_key,
        front_key=front_key,
        back_worker=back["worker"],
        front_worker=front["worker"],
        timeout=str(timeout),
    )


def split_target(workspace_id: str, root_pane: str | None) -> Pane:
    """The pane arm may split: the worktree root herdr named, else the first free pane.

    A plugin pane (reviewr, file viewer) can occupy the first slot, so pane order is
    not a safe guess: prefer what herdr told us, then the first pane with no agent.
    """
    if root_pane:
        pane = HERDR.get_pane(root_pane)
        if pane is not None:
            return pane
    panes = HERDR.list_panes(workspace_id)
    if not panes:
        raise FlowError(f"workspace {workspace_id} has no panes")
    free = [pane for pane in panes if not pane.agent]
    # A labelled free pane is usually a plugin surface; a bare one is the shell.
    for pane in free:
        if not pane.label:
            return pane
    if free:
        return free[0]
    return panes[0]


def arm_worktree(
    target: dict,
    workspace_id: str,
    cwd: str,
    kind: str,
    root_pane: str | None = None,
    where: str | None = None,
    state_dir: Path | None = None,
    base: str | None = None,
    task: str | None = None,
) -> int:
    """A worktree workspace already exists: split its root pane instead of applying a recipe."""
    pane = split_target(workspace_id, root_pane)
    root = pane.pane_id
    if pane.agent:
        raise FlowError(
            f"workspace {workspace_id}: pane {root} already hosts an agent "
            f"({pane.agent}); refusing to split it. Give each parallel flow its own "
            "worktree workspace."
        )
    if "developer" not in target["agents"] or "review" not in target["agents"]:
        raise FlowError(f"{target['name']}: worktree arming expects developer+review gates")

    right = HERDR.split_pane(root, "right", 0.66, cwd)
    bottom = HERDR.split_pane(right, "down", 0.5, cwd)
    slots = {"developer": root, "qa": right, "review": bottom}
    for label, pane_id in slots.items():
        HERDR.rename_pane(pane_id, label)

    print(f"{target['name']}: worktree armado en {where or workspace_id} ({cwd})")
    for label, agent in target["agents"].items():
        pane_id = slots.get(label)
        if not pane_id:
            print(f"  - {label}: sin pane, salteado")
            continue
        if HERDR.agent_exists(agent):
            print(f"  - {label}: {agent} ya existe, salteado")
            continue
        started = HERDR.start_agent(agent, kind, pane_id)
        if not started.ok:
            print(f"  - {label}: {agent} FALLO: {started.detail}", file=sys.stderr)
            return EXIT_HERDR
        print(f"  - {label}: {agent} arrancado en {pane_id}")
    if state_dir is not None and target.get("base"):
        record_flow(state_dir, target["name"], cwd, base, task)
    return EXIT_OK


def find_worktree(base_path: str, branch: str) -> Worktree | None:
    """The linked worktree already checked out on this branch, if there is one.

    The source checkout is never reused: it is the base repo, not a flow.

    Flow keys are usually typed as slugs ("fix-landing") while git reports the
    branch as written ("fix/landing"), so an exact match wins and a slug match
    is the fallback. Two branches can share a slug; that ambiguity is refused
    instead of guessing which worktree the flow owns.
    """
    linked = [worktree for worktree in HERDR.list_worktrees(base_path) if worktree.is_linked]
    for worktree in linked:
        if worktree.branch == branch:
            return worktree
    wanted = slugify(branch)
    matches = [worktree for worktree in linked if slugify(worktree.branch or "") == wanted]
    if len(matches) > 1:
        names = ", ".join(sorted(str(worktree.branch) for worktree in matches))
        raise FlowError(
            f"branch {branch!r} matches more than one worktree ({names}). Use the exact "
            "branch name in the flow key so herdr-flow knows which one to reopen."
        )
    return matches[0] if matches else None


FETCH_TIMEOUT_S = 120


def fresh_start_point(checkout: str, base: str) -> str:
    """The ref a new flow branch starts from: ``origin/<base>`` fetched right now.

    Every new task starts from what is upstream, not from whatever the main checkout
    last pulled. The main checkout's working tree is never touched (fetch, not pull).
    A repo without an origin remote starts from its local ``base``.
    """
    if (
        base.startswith("-")
        or subprocess.run(
            ["git", "-C", checkout, "check-ref-format", "--branch", base],
            capture_output=True,
            text=True,
        ).returncode
        != 0
    ):
        raise FlowError(f"{checkout}: not a base branch name: {base!r}")
    if not git_out(checkout, "remote", "get-url", "origin"):
        return base
    refspec = f"+refs/heads/{base}:refs/remotes/origin/{base}"
    try:
        proc = subprocess.run(
            ["git", "-C", checkout, "fetch", "--quiet", "origin", refspec],
            capture_output=True,
            text=True,
            timeout=FETCH_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as exc:
        raise FlowError(
            f"{checkout}: git fetch origin {base} timed out; no worktree was created"
        ) from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit {proc.returncode}"
        raise FlowError(
            f"{checkout}: git fetch origin {base} failed ({detail}); no worktree was created"
        )
    return f"origin/{base}"


def open_or_create_worktree(
    target: dict, existing: Worktree | None, trust: bool, start: str | None = None
) -> tuple[str, str, str]:
    """Give this flow its own worktree and return (workspace_id, cwd, root_pane_id)."""
    # Reopen by the branch the worktree actually has: a slugged flow key
    # ("fix-landing") would point at a different branch than git's "fix/landing".
    branch = (existing.branch if existing else None) or target["branch"]
    opened = HERDR.open_worktree(
        target["path"], branch, target["name"], create=existing is None, trust=trust, base=start
    )
    return opened.workspace_id, opened.path, opened.root_pane_id


def caller_workspace(target: dict) -> str:
    """The workspace the human is standing in: the new tab lands there, not in a new space.

    `arm` runs inside a herdr pane, so HERDR_WORKSPACE_ID names the workspace that
    should receive the tab. A stale id or a run outside herdr falls back to the
    repo's configured workspace label.
    """
    inherited = os.environ.get("HERDR_WORKSPACE_ID")
    for candidate in (inherited, target.get("workspace")):
        if not candidate:
            continue
        try:
            return resolve_workspace(candidate)
        except FlowError:
            continue
    raise FlowError(
        f"{target['name']}: cannot tell which workspace should host the tab. Run this "
        "from a herdr pane, or give the repo a 'workspace' in flow.json."
    )


def arm_branch_worktree(
    target: dict,
    kind: str,
    blocked: list[str],
    dry_run: bool,
    trust: bool,
    state_dir: Path | None = None,
    base: str | None = None,
    task: str | None = None,
    base_branch: str | None = None,
) -> int:
    """One worktree per flow: parallel arms never share a working tree.

    A new worktree starts from its base fetched right now (:func:`fresh_start_point`):
    ``base`` (the PR base given to arm), else the repo's ``base_branch``, else origin HEAD.
    """
    base_path = target.get("path")
    if not base_path:
        raise FlowError(
            f"flow key {target['name']!r}: repo {target['base']!r} needs 'path' (its main "
            "checkout) in flow.json so each flow can own a worktree"
        )
    existing = find_worktree(base_path, target["branch"])
    if dry_run:
        plan = {
            "would_open_worktree" if existing else "would_create_worktree": (
                existing.branch if existing else None
            )
            or target["branch"],
            "cwd": base_path,
            "worktree_path": existing.path if existing else None,
            "tab": {
                "workspace": os.environ.get("HERDR_WORKSPACE_ID") or target.get("workspace"),
                "label": target["name"],
            },
            "agents": target["agents"],
            "kind": kind,
            "existing_agents": blocked,
        }
        print(json.dumps(plan, indent=1, ensure_ascii=False))
        return EXIT_OK

    # Only a new worktree is synced with its base: an existing one keeps its branch as is,
    # so a flow in progress never meets a merge conflict it did not ask for.
    start = None
    if existing is None:
        start = fresh_start_point(base_path, base or base_branch or default_base(base_path))
    workspace_id, cwd, root_pane = open_or_create_worktree(target, existing, trust, start)
    print(f"{target['name']}: worktree {cwd}")

    # herdr can only open a worktree as its own workspace. The tab is where it
    # belongs: move the root pane into the caller's workspace and drop the empty
    # space, so a parallel flow sits next to the repo instead of far down the list.
    host = caller_workspace(target)
    if host == workspace_id:
        return arm_worktree(
            target, workspace_id, cwd, kind, root_pane, state_dir=state_dir, base=base, task=task
        )

    root_pane, tab_id = HERDR.move_pane_to_new_tab(root_pane, host, target["name"])
    # herdr drops the worktree workspace on its own once the last pane leaves; a
    # close that finds it gone already did what we wanted. Any other failure is real.
    closed = HERDR.close_workspace(workspace_id)
    if not closed.ok and "workspace_not_found" not in closed.detail:
        print(f"  - workspace {workspace_id}: no se pudo cerrar ({closed.detail})", file=sys.stderr)
    return arm_worktree(
        target,
        host,
        cwd,
        kind,
        root_pane,
        where=f"tab {tab_id} de {host}",
        state_dir=state_dir,
        base=base,
        task=task,
    )


def arm_task(target: dict, args: argparse.Namespace) -> str | None:
    """The `--task-file` text to store, checked before anything is touched.

    Only a repo flow with a watcher can deliver a task, and only a recorded flow gets a
    watcher: a layout flow records itself only when its repo has a 'path'.
    """
    if args.task_file is None:
        return None
    if target.get("orchestrator"):
        raise FlowError(f"--task-file applies to repo flows, not to parent {target['name']!r}")
    if not (args.cwd or args.workspace_id or target.get("branch") or target.get("path")):
        raise FlowError(
            f"{target['name']}: --task-file needs a watched flow, but repo {target['base']!r} "
            "has no 'path' in flow.json (add it, or arm with --cwd and --workspace-id)"
        )
    return read_task_file(args.task_file)


def cmd_arm(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    target = arm_target(config, args.name, args.state_dir, args.agent_suffix)
    require_branch_key(config, target)
    task = arm_task(target, args)
    if args.agent_suffix is not None:
        holder = suffix_holder(config, args.state_dir, target, args.agent_suffix)
        if holder:
            raise AgentSuffixInUseError(
                f"agent suffix {args.agent_suffix!r} is in use by live flow {holder!r} of repo "
                f"{target['base']!r}. Nothing was applied. Pick another suffix, or "
                f"`herdr-flow down {holder}` first."
            )
    kind = (config.get("defaults") or {}).get("agent_kind", "pi")

    # Refuse before any mutation: arming a flow whose agents are alive would only
    # create an empty tab and leave two flows pointing at the same panes.
    blocked: list[str] = []
    if target.get("base"):
        blocked = [agent for agent in target["agents"].values() if HERDR.agent_exists(agent)]
    if blocked and not args.dry_run:
        base = target["base"]
        raise AlreadyArmedError(
            f"{target['name']}: flow already armed ({', '.join(blocked)}). Nothing was applied. "
            f"For a parallel flow use another key: '{base}@<other-branch>' in its own worktree, "
            f"or '{base}#2' for a second slot. Close those agents to re-arm this exact flow."
        )
    if args.agent_suffix is not None and not args.dry_run:
        # Persisted before any agent starts, so a half-armed flow is still torn down
        # by its suffixed names.
        RepoState(args.state_dir, args.name).save_agent_suffix(args.agent_suffix)

    if args.cwd or args.workspace_id:
        if not (args.cwd and args.workspace_id):
            raise FlowError("--cwd and --workspace-id must be given together")
        if args.dry_run:
            print(
                json.dumps(
                    {
                        "would_split": args.workspace_id,
                        "cwd": args.cwd,
                        "agents": target["agents"],
                        "kind": kind,
                        "existing_agents": blocked,
                    },
                    indent=1,
                    ensure_ascii=False,
                )
            )
            return EXIT_OK
        return arm_worktree(
            target,
            args.workspace_id,
            args.cwd,
            kind,
            state_dir=args.state_dir,
            base=args.base,
            task=task,
        )

    # A branch key is a flow of its own: it gets its own worktree, never a shared one.
    if target.get("branch"):
        return arm_branch_worktree(
            target,
            kind,
            blocked,
            args.dry_run,
            args.trust_repository,
            state_dir=args.state_dir,
            base=args.base,
            task=task,
            base_branch=repo_entry(config, target).get("base_branch"),
        )

    workspace_id = resolve_workspace(target["workspace"])

    if args.dry_run:
        print(
            json.dumps(
                {
                    "would_apply": target["layout"],
                    "workspace": workspace_id,
                    "agents": target["agents"],
                    "kind": kind,
                    "existing_agents": blocked,
                },
                indent=1,
                ensure_ascii=False,
            )
        )
        return EXIT_OK

    apply = subprocess.run(
        ["herdr-layout", "apply", target["layout"], "--workspace", target["workspace"], "--apply"],
        capture_output=True,
        text=True,
    )
    if apply.returncode != 0:
        raise HerdrError(f"herdr-layout apply failed: {(apply.stderr or apply.stdout).strip()}")
    match = re.search(r"as tab (\S+)", apply.stdout or "")
    if not match:
        raise HerdrError(f"herdr-layout apply: no tab id in {(apply.stdout or '').strip()!r}")
    tab_id = match.group(1)

    panes = {}
    for pane in HERDR.list_panes(workspace_id):
        if pane.tab_id == tab_id and pane.label:
            panes[pane.label] = pane.pane_id

    print(f"{target['name']}: layout {target['layout']} aplicado como tab {tab_id}")
    started: list[str] = []
    for label, agent in target["agents"].items():
        pane_id = panes.get(label)
        if not pane_id:
            print(f"  - {label}: sin pane en el layout, salteado")
            continue
        if HERDR.agent_exists(agent):
            print(f"  - {label}: {agent} ya existe, salteado")
            continue
        spawned = HERDR.start_agent(agent, kind, pane_id)
        if not spawned.ok:
            print(f"  - {label}: {agent} FALLO: {spawned.detail}", file=sys.stderr)
            return EXIT_HERDR
        print(f"  - {label}: {agent} arrancado en {pane_id}")
        started.append(agent)

    if target.get("orchestrator") and target["orchestrator"] in started:
        brief = build_orchestrator_brief(config, target["name"])
        timeout = (config.get("defaults") or {}).get("timeout_ms", DEFAULT_TIMEOUT_MS)
        handed = HERDR.prompt_agent(target["orchestrator"], brief, timeout)
        if not handed.ok:
            print(f"  - orquestador: brief FALLO: {handed.detail}", file=sys.stderr)
            return EXIT_HERDR
        print(f"  - orquestador: brief entregado a {target['orchestrator']}")
    if target.get("base") and target.get("path"):
        record_flow(args.state_dir, target["name"], target["path"], args.base, task)
        RepoState(args.state_dir, target["name"]).record_event("owner", "arm", "ok")
    return EXIT_OK


def cmd_brief(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.name not in (config.get("parents") or {}):
        known = ", ".join(sorted(config.get("parents") or {})) or "(none)"
        raise FlowError(f"no parent {args.name!r} (have: {known})")
    print(build_orchestrator_brief(config, args.name))
    return EXIT_OK


def cmd_down(args: argparse.Namespace) -> int:
    """Free the desk: close this flow's live agents, then reset its rounds.

    Rules:
      * only the exact agent names this key owns are closed, so `down repo` never
        touches a parallel `repo#2` flow over the same checkout;
      * a failed close leaves the round and the inbox untouched: a half-torn flow
        must never look like a fresh task;
      * a flow with nothing alive is already down, so `down` is idempotent.
    """
    config = load_config(args.config)
    names = flow_agents(config, args.repo, args.state_dir)
    panes = live_agents(names)

    if args.dry_run:
        print(
            json.dumps(
                {"would_close_panes": panes, "agents": names, "reset_state": not args.keep_state},
                indent=1,
                ensure_ascii=False,
            )
        )
        return EXIT_OK

    if args.repo not in (config.get("parents") or {}):
        stop_watcher(args.repo)
        state = RepoState(args.state_dir, args.repo)
        if state.cwd_file.exists():
            gitdir = git_out(state.cwd_file.read_text().strip(), "rev-parse", "--absolute-git-dir")
            if gitdir:
                (Path(gitdir) / "herdr-flow-key").unlink(missing_ok=True)
        print(f"  - watcher {unit_name(args.repo)} detenido")
    closed: list[str] = []
    failed: list[str] = []
    for name, pane_id in panes.items():
        outcome = HERDR.close_pane(pane_id)
        if not outcome.ok:
            failed.append(name)
            print(f"  - {name}: no se pudo cerrar {pane_id} ({outcome.detail})", file=sys.stderr)
            continue
        print(f"  - {name}: cerrado {pane_id}")
        closed.append(name)

    if failed:
        print(
            f"{args.repo}: {len(closed)} cerrado(s), {len(failed)} con error; "
            "ronda y bandeja intactas",
            file=sys.stderr,
        )
        return EXIT_HERDR

    suffix = ""
    if args.repo not in (config.get("parents") or {}):
        try:
            for line in route_late(
                RepoState(args.state_dir, args.repo),
                resolve_flow(config, args.repo, args.state_dir),
                all_pending=True,
            ):
                print(f"  - último chequeo: {line}")
        except (FlowError, HerdrError) as exc:
            print(f"  - último chequeo falló: {exc}", file=sys.stderr)
    if not args.keep_state:
        count, moved = reset_state(RepoState(args.state_dir, args.repo))
        suffix = f", ronda 0, {count} hallazgo(s) archivados en {moved}" if moved else ", ronda 0"
    print(f"{args.repo}: {len(closed)} agente(s) cerrados{suffix}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="herdr-flow",
        description="Deterministic findings relay with a hard round cap.",
    )
    parser.add_argument("--config", default=DEFAULT_CONFIG, help=f"default {DEFAULT_CONFIG}")
    parser.add_argument("--state-dir", default=None, help="default $XDG_STATE_HOME/herdr/flow")
    sub = parser.add_subparsers(dest="command", required=True)

    post = sub.add_parser("post", help="a role records one finding")
    post.add_argument("repo")
    post.add_argument("role")
    post.add_argument("-m", "--message", help="finding body (default: stdin)")
    post.add_argument(
        "--diff", help="hash of the diff this finding is about (late-finding routing)"
    )
    post.set_defaults(func=cmd_post)

    status = sub.add_parser("status", help="pending findings and round per flow key")
    status.add_argument("repo", nargs="?")
    status.set_defaults(func=cmd_status)

    drain = sub.add_parser("drain", help="consolidate the inbox into one prompt")
    drain.add_argument("repo")
    drain.add_argument("--dry-run", action="store_true", help="print the prompt, send nothing")
    drain.set_defaults(func=cmd_drain)

    reset = sub.add_parser("reset", help="new task: round back to 0, inbox archived")
    reset.add_argument("repo")
    reset.set_defaults(func=cmd_reset)

    purge = sub.add_parser("purge", help="delete the inbox for good: no archive, no undo")
    purge.add_argument("repo", nargs="?", help="flow key repo[@branch][#instance]")
    purge.add_argument("--all", action="store_true", help="every flow key, configured or on disk")
    purge.add_argument("--yes", action="store_true", help="confirm the permanent deletion")
    purge.add_argument(
        "--dry-run", action="store_true", help="list what would be deleted, delete nothing"
    )
    purge.set_defaults(func=cmd_purge)

    down = sub.add_parser("down", help="close this flow's agents, then reset its rounds")
    down.add_argument("repo", help="flow key repo[@branch][#instance], or a parent name")
    down.add_argument("--dry-run", action="store_true", help="print the plan, close nothing")
    down.add_argument(
        "--keep-state",
        action="store_true",
        help="close the panes but keep the round counter and the inbox",
    )
    down.set_defaults(func=cmd_down)

    arm = sub.add_parser("arm", help="materialise a repo or parent tab and start its agents")
    arm.add_argument(
        "name", help="flow key repo[@branch][#instance], or a parent name from flow.json"
    )
    arm.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    arm.add_argument(
        "--workspace-id", help="existing workspace (worktree): split instead of applying a recipe"
    )
    arm.add_argument("--cwd", help="worktree checkout path; required with --workspace-id")
    arm.add_argument(
        "--trust-repository",
        action="store_true",
        help="grant herdr Git trust while creating this flow's worktree "
        "(only for a repository you have verified)",
    )
    arm.add_argument("--base", help="PR base branch (default: repo 'base_branch' or origin HEAD)")
    arm.add_argument(
        "--task-file",
        help="Markdown task the developer receives after the flow contract, in its first turn",
    )
    arm.add_argument(
        "--agent-suffix",
        help="name the agents <worker>-<suffix>/<gate>-<suffix> ([a-z0-9]+) "
        "instead of using the branch; persisted for every later command",
    )
    arm.set_defaults(func=cmd_arm)

    brief = sub.add_parser("brief", help="print a parent orchestrator role contract")
    brief.add_argument("name", help="parent name from flow.json")
    brief.set_defaults(func=cmd_brief)

    review = sub.add_parser("review", help="wake the review gates for the current round")
    review.add_argument("repo")
    review.add_argument("--role", help="prompt only this gate (partial review)")
    review.add_argument("--dry-run", action="store_true", help="print the briefs, send nothing")
    review.add_argument("--serial", action="store_true", help="prompt gates one by one")
    review.set_defaults(func=cmd_review)

    precheck = sub.add_parser(
        "precheck", help="run the repo's deterministic pre-review checks on the diff"
    )
    precheck.add_argument("repo")
    precheck.add_argument("--cwd", help="checkout to check (default: the flow's checkout)")
    precheck.add_argument("--dry-run", action="store_true", help="list checks, run nothing")
    precheck.set_defaults(func=cmd_precheck)

    check_tests = sub.add_parser(
        "check-tests",
        help="deterministic guard against deleted, skipped, or weakened tests in the diff",
    )
    check_tests.add_argument(
        "--base", default="HEAD", help="git base ref to diff against (default: HEAD)"
    )
    check_tests.add_argument(
        "--severity",
        choices=("warn", "required"),
        default=DEFAULT_TEST_INTEGRITY_SEVERITY,
        help="warn (exit 0) or required (exit 1 on findings); default: warn",
    )
    check_tests.add_argument(
        "--justification",
        default="",
        help="optional justification note (e.g. PR description) for intentional test updates",
    )
    check_tests.add_argument("--cwd", default=None, help="git checkout directory (default: cwd)")
    check_tests.add_argument("--json", action="store_true", help="print JSON report")
    check_tests.set_defaults(func=cmd_check_tests)

    verdict = sub.add_parser("verdict", help="a gate records pass/fail for one diff hash")
    verdict.add_argument("repo")
    verdict.add_argument("role")
    verdict.add_argument("diff_hash")
    group = verdict.add_mutually_exclusive_group(required=True)
    group.add_argument("--pass", dest="passed", action="store_true")
    group.add_argument("--fail", dest="passed", action="store_false")
    verdict.add_argument(
        "--spec-unmet",
        type=_non_negative,
        default=0,
        metavar="N",
        help="how many acceptance criteria the gate found unmet or unverifiable "
        "(spec check); above 0 a --pass is recorded as a fail, with a finding",
    )
    verdict.add_argument(
        "--tests-output",
        metavar="FILE",
        help="a test runner's output ('-' for stdin); a --pass of a gate "
        "whose profile says tests=required needs it",
    )
    verdict.set_defaults(func=cmd_verdict)

    baseline = sub.add_parser(
        "tests-baseline", help="record how many tests the base runs (from a runner's output)"
    )
    baseline.add_argument("repo")
    baseline.add_argument(
        "--tests-output",
        metavar="FILE",
        required=True,
        help="the output of the suite run on the base ('-' for stdin)",
    )
    baseline.set_defaults(func=cmd_tests_baseline)

    gate = sub.add_parser("gate", help="pre-commit: 0 only if every gate passed this exact diff")
    gate.add_argument("repo")
    gate.add_argument("--cwd", help="checkout to hash (default: current dir)")
    gate.set_defaults(func=cmd_gate)

    watch = sub.add_parser("watch", help="per-flow loop: auto review + drain (started by arm)")
    watch.add_argument("repo")
    watch.set_defaults(func=cmd_watch)

    accept = sub.add_parser(
        "accept-delivery",
        help="confirm the PR the flow found as its delivery (e.g. one you merged)",
    )
    accept.add_argument("repo")
    accept.set_defaults(func=cmd_accept_delivery)

    add_wait_parser(sub)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.state_dir = Path(args.state_dir).expanduser() if args.state_dir else default_state_dir()
    try:
        return args.func(args)
    except AlreadyArmedError as exc:
        print(f"herdr-flow: {exc}", file=sys.stderr)
        return EXIT_ALREADY_ARMED
    except FlowError as exc:
        print(f"herdr-flow: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except HerdrError as exc:
        print(f"herdr-flow: {exc}", file=sys.stderr)
        return EXIT_HERDR


if __name__ == "__main__":
    sys.exit(main())

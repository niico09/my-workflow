"""``herdr-init [PATH]``: profile the repos of a parent directory and cache their context.

Writes ``<PATH>/.herdr/manifest.json`` and ``<PATH>/.herdr/context/<repo>.md``; when
PATH is a git work tree, ``.herdr/`` is added once to its local ``info/exclude``.
With ``--register`` it also adds the parent and any missing repo to herdr-flow's config
(add-only, with a timestamped backup). Exit codes: 0 done, 8 done but some LLM steps
fell back to deterministic output, 1 usage or config error.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.adapters.claude_cli_runner import DEFAULT_MODEL, ClaudeCliRunner
from herdr_kit.adapters.flow_config_file import DEFAULT_CONFIG_PATH, FlowConfigDocumentFile
from herdr_kit.adapters.fs_harness import load_selected_harness
from herdr_kit.adapters.fs_workspace import (
    FilesystemDocSource,
    FilesystemRepoScanner,
    FilesystemWorkspaceStore,
    GitExcludeFile,
)
from herdr_kit.adapters.pi_cli_runner import PiCliRunner
from herdr_kit.adapters.system_clock import SystemClock
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_PARTIAL, EXIT_USAGE
from herdr_kit.flow.domain.errors import ConfigError
from herdr_kit.harness.domain.harness import HarnessError
from herdr_kit.shared.agent_fallback import FallbackRunner
from herdr_kit.workspace.application.init_workspace import InitWorkspace, WorkspacePorts
from herdr_kit.workspace.application.llm_steps import LlmSteps
from herdr_kit.workspace.application.local_exclude import (
    OUTPUTS_PATTERN,
    ExcludeState,
    exclude_outputs,
)
from herdr_kit.workspace.application.register import RegisterWorkspace, registration_for
from herdr_kit.workspace.domain.registration import RegistrationError

if TYPE_CHECKING:
    from herdr_kit.shared.agent_fallback import BackendSwitch
    from herdr_kit.shared.ports.agent_runner import AgentRunner
    from herdr_kit.workspace.application.init_workspace import InitPlan, InitReport
    from herdr_kit.workspace.application.local_exclude import ExcludeResult
    from herdr_kit.workspace.application.register import RegisterReport
    from herdr_kit.workspace.domain.classification import RepoKind


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="herdr-init",
        description="Classify the git repos under PATH and cache a manifest plus "
        "per-repo context digests in PATH/.herdr.",
    )
    parser.add_argument("path", nargs="?", default=".", help="parent directory (default: .)")
    parser.add_argument("--dry-run", action="store_true", help="print the plan; write nothing")
    parser.add_argument("--force", action="store_true", help="regenerate everything")
    parser.add_argument("--no-llm", action="store_true", help="deterministic digests only")
    parser.add_argument(
        "--harness",
        metavar="DIR",
        help="harness directory (harness.toml + templates); default: $HERDR_HARNESS, "
        "else the bundled one",
    )
    parser.add_argument(
        "--model", default=DEFAULT_MODEL, help=f"Claude model (default {DEFAULT_MODEL})"
    )
    parser.add_argument("--pi-model", help="pi model pattern for the fallback (default: pi's)")
    parser.add_argument(
        "--register", action="store_true", help="add the parent and new repos to herdr-flow"
    )
    parser.add_argument(
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help=f"herdr-flow config (default {DEFAULT_CONFIG_PATH})",
    )
    return parser


def _announce(switch: BackendSwitch) -> None:
    print(
        f"herdr-init: {switch.from_backend} quota exhausted ({switch.reason}); "
        f"continuing with {switch.to_backend}",
        file=sys.stderr,
    )


def build_runner(args: argparse.Namespace) -> AgentRunner:
    """Claude first; pi takes over for the rest of the run once Claude hits a quota."""
    return FallbackRunner(
        ClaudeCliRunner(model=args.model), PiCliRunner(model=args.pi_model), on_switch=_announce
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    parent = Path(args.path).expanduser().resolve()
    if not parent.is_dir():
        print(f"herdr-init: not a directory: {parent}", file=sys.stderr)
        return EXIT_USAGE
    store = FilesystemWorkspaceStore(parent)
    scanner = FilesystemRepoScanner(parent)
    ports = WorkspacePorts(scanner, FilesystemDocSource(parent), store, scanner)
    use_llm = not (args.no_llm or args.dry_run)
    try:
        harness = load_selected_harness(args.harness, os.environ)
        llm = LlmSteps(build_runner(args), harness) if use_llm else None
    except HarnessError as exc:
        print(f"herdr-init: {exc}", file=sys.stderr)
        return EXIT_USAGE
    use_case = InitWorkspace(str(parent), ports, SystemClock(), llm)
    plan = use_case.plan(force=args.force)
    if args.dry_run:
        print(render_plan(plan, llm=not args.no_llm))
        kinds = [(r.location.name, r.classification.kinds) for r in plan.repos]
        return register(args, parent, kinds) if args.register else EXIT_OK
    report = use_case.apply(plan)
    print(render_report(report, store.manifest_path))
    exclude_line = render_exclude(exclude_outputs(GitExcludeFile(parent)))
    if exclude_line:
        print(exclude_line)
    code = EXIT_PARTIAL if report.warnings else EXIT_OK
    if args.register:
        kinds = [(r.name, r.kinds) for r in report.manifest.repos]
        return register(args, parent, kinds) or code
    return code


def register(
    args: argparse.Namespace, parent: Path, repos: list[tuple[str, tuple[RepoKind, ...]]]
) -> int:
    use_case = RegisterWorkspace(FlowConfigDocumentFile(args.config), SystemClock())
    try:
        report = use_case.run(registration_for(str(parent), repos), dry_run=args.dry_run)
    except (ConfigError, RegistrationError) as exc:
        print(f"herdr-init: register: {exc}", file=sys.stderr)
        return EXIT_USAGE
    print(render_registration(report, dry_run=args.dry_run))
    return EXIT_OK


def render_plan(plan: InitPlan, *, llm: bool) -> str:
    lines = [f"herdr-init plan for {plan.parent} (dry run: nothing written, no LLM called)"]
    for repo in plan.repos:
        kinds = "+".join(k.value for k in repo.classification.kinds)
        lines.append(
            f"  repo {repo.location.name}: {kinds} "
            f"({repo.classification.confidence.value}) [{repo.action.value}]"
        )
    for doc in plan.docs:
        summary = " (summary)" if doc.needs_summary else ""
        lines.append(f"  doc  {doc.path}: {doc.category.value} [{doc.action.value}]{summary}")
    for folder in plan.folders:
        summary = " (summary)" if folder.needs_summary else ""
        lines.append(
            f"  dir  {folder.path}: {folder.listing.total} files [{folder.action.value}]{summary}"
        )
    lines.append(f"  digests and summaries by: {'LLM (claude, pi fallback)' if llm else 'no LLM'}")
    lines += [f"warning: {w}" for w in plan.warnings]
    return "\n".join(lines)


def render_report(report: InitReport, manifest_path: Path) -> str:
    state = "written" if report.written else "unchanged"
    lines = [f"herdr-init: manifest {state}: {manifest_path}"]
    for repo in report.manifest.repos:
        kinds = "+".join(k.value for k in repo.kinds)
        mark = " (regenerated)" if repo.name in report.regenerated_repos else ""
        lines.append(f"  repo {repo.name}: {kinds}, digest {repo.digest_source.value}{mark}")
    lines.append(f"  docs indexed: {len(report.manifest.docs)}")
    lines += [f"warning: {w}" for w in report.warnings]
    return "\n".join(lines)


def render_exclude(result: ExcludeResult) -> str | None:
    if result.state is ExcludeState.ADDED:
        return f"  git: added {OUTPUTS_PATTERN} to {result.location}"
    if result.state is ExcludeState.PRESENT:
        return f"  git: {OUTPUTS_PATTERN} already excluded in {result.location}"
    return None


def render_registration(report: RegisterReport, *, dry_run: bool) -> str:
    if not report.changes:
        head = f"register: {report.config} already has everything"
    elif report.written:
        head = f"register: updated {report.config} (backup: {report.backup or 'none, new file'})"
    else:
        head = f"register: would update {report.config}" if dry_run else "register: not written"
    lines = [head, *(f"  {change}" for change in report.changes)]
    lines += [f"  skipped {reason}" for reason in report.skipped]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())

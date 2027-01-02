"""herdr-orq drain-patterns: mine archived drain findings into deterministic rules.

Reads archived findings under the flow archives, drops noise (placeholder-only bodies and
the notices the flow writes itself), groups repeated findings per repo by deterministic
category (or a normalized fallback key), and prints each pattern with a concrete check to
promote it into: a lint rule, a pyright type check, an import-linter contract or a
regression test.

Optional --pr-comments OWNER/REPO adds the review comments humans left on that
repository's pull requests, read with gh api (GET only). --promote ID --target REF and
--dismiss ID record a pattern in a local registry so it stops resurfacing. Nothing is
written to a repository or to GitHub, and every sample is masked like the other reports.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

from herdr_kit.adapters.atomic_file import write_atomic
from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.cli.orq_traces import state_root
from herdr_kit.orchestration.domain.drain_patterns import (
    DEFAULT_MIN_COUNT,
    DEFAULT_MIN_ROUNDS,
    AdmissionCriteria,
    ArchivedFinding,
    DrainPattern,
    DrainPatternsReport,
    EvidenceCheck,
    Registry,
    RegistryEntry,
    evaluate_admission,
    hide_resolved,
    mine_drain_patterns,
    parse_archived_finding,
    parse_evidence,
    parse_registry,
    render_registry,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from herdr_kit.cli.orq_report import SubParsers

REGISTRY_ENV = "HERDR_DRAIN_PATTERNS_REGISTRY"
GH_TIMEOUT_S = 60.0
EVIDENCE_TIMEOUT_S = 60.0


def add_drain_patterns_parser(commands: SubParsers) -> None:
    """Register the drain-patterns subcommand on herdr-orq's subparsers."""
    parser = commands.add_parser(
        "drain-patterns",
        help="mine repeated archived drain findings and propose deterministic checks",
    )
    parser.add_argument("--flow", default=None, metavar="KEY", help="only this flow key")
    parser.add_argument(
        "--flow-state-dir",
        default=None,
        metavar="DIR",
        help="flow state root (default $XDG_STATE_HOME/herdr/flow)",
    )
    parser.add_argument(
        "--min",
        type=_positive,
        default=DEFAULT_MIN_COUNT,
        metavar="N",
        help=f"only patterns seen at least N times (default {DEFAULT_MIN_COUNT})",
    )
    parser.add_argument(
        "--pr-comments",
        action="append",
        default=None,
        metavar="OWNER/REPO",
        help="also mine human review comments on this GitHub repository's PRs "
        "(read-only gh api; repeatable)",
    )
    parser.add_argument(
        "--registry",
        default=None,
        metavar="FILE",
        help="promotion registry (default $HERDR_DRAIN_PATTERNS_REGISTRY or "
        "<flow state root>/../drain-patterns-registry.json)",
    )
    parser.add_argument(
        "--include-resolved",
        action="store_true",
        help="also show patterns marked promoted or dismissed",
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--promote", default=None, metavar="ID", help="mark a pattern promoted")
    action.add_argument("--dismiss", default=None, metavar="ID", help="mark a pattern dismissed")
    parser.add_argument(
        "--target",
        default=None,
        metavar="REF",
        help="with --promote: the rule, test or check the pattern became",
    )
    parser.add_argument(
        "--evidence-cmd",
        default=None,
        metavar="CMD",
        help="with --promote: deterministic check failing without fix and passing with fix",
    )
    parser.add_argument(
        "--without-fix-dir",
        default=None,
        metavar="DIR",
        help="with --promote --evidence-cmd: directory without the fix (check must fail)",
    )
    parser.add_argument(
        "--with-fix-dir",
        default=None,
        metavar="DIR",
        help="with --promote --evidence-cmd: directory with the fix (check must pass)",
    )
    parser.add_argument(
        "--baseline-dir",
        default=None,
        metavar="DIR",
        help="with --promote --evidence-cmd: optional baseline directory (must pass with 0 FP)",
    )
    parser.add_argument(
        "--evidence-json",
        default=None,
        metavar="FILE",
        help="with --promote: JSON file with pre-recorded executable evidence",
    )
    parser.add_argument(
        "--min-rounds",
        type=_positive,
        default=DEFAULT_MIN_ROUNDS,
        metavar="N",
        help=f"with --promote: minimum distinct rounds/flows (default {DEFAULT_MIN_ROUNDS})",
    )
    parser.add_argument(
        "--evidence-timeout",
        type=float,
        default=EVIDENCE_TIMEOUT_S,
        metavar="SEC",
        help=f"with --promote --evidence-cmd: timeout in seconds (default {EVIDENCE_TIMEOUT_S:g})",
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    parser.set_defaults(parent=".")


def run_drain_patterns(
    args: argparse.Namespace,
    out: Callable[[str], None] = print,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Mine patterns, or record a promotion or dismissal in the registry."""
    env = os.environ if environ is None else environ
    root = state_root(args, env)
    registry_path = _registry_path(args, root, env)
    registry = _read_registry(registry_path)

    if args.promote is not None or args.dismiss is not None:
        return _record(args, root, registry_path, registry, out)
    if args.target is not None:
        print("herdr-orq drain-patterns: --target only applies with --promote", file=sys.stderr)
        return EXIT_USAGE

    findings = list(load_archived_findings(root, flow=args.flow))
    notes: list[str] = []
    requested: list[str] = args.pr_comments or []
    for repo in requested:
        comments, note = load_pr_review_comments(repo)
        findings.extend(comments)
        if note:
            notes.append(note)
    report = mine_drain_patterns(findings, min_count=args.min)
    report = hide_resolved(report, registry, include_resolved=args.include_resolved)
    if args.json:
        document = report.to_document()
        if notes:
            document["notes"] = notes
        out(json.dumps(document, indent=1, ensure_ascii=False))
    else:
        text = render_drain_patterns(report, flow=args.flow)
        out("\n".join([text, *(f"  note: {note}" for note in notes)]))
    return EXIT_OK


def _record(
    args: argparse.Namespace,
    root: Path,
    registry_path: Path,
    registry: Registry,
    out: Callable[[str], None],
) -> int:
    if args.dismiss is not None and args.target is not None:
        print("herdr-orq drain-patterns: --target only applies with --promote", file=sys.stderr)
        return EXIT_USAGE
    if args.promote is not None:
        return _promote_with_evidence(args, root, registry_path, registry, out)
    pattern_id = str(args.dismiss)
    registry[pattern_id] = RegistryEntry(status="dismissed")
    return _save_registry_and_report(registry_path, registry, pattern_id, out, EXIT_OK)


def _promote_with_evidence(
    args: argparse.Namespace,
    root: Path,
    registry_path: Path,
    registry: Registry,
    out: Callable[[str], None],
) -> int:
    pattern_id: str = args.promote
    evidence, load_error = _collect_evidence(args)
    if load_error is not None:
        registry[pattern_id] = RegistryEntry(
            status="rejected",
            target=args.target,
            rejection_reasons=(load_error,),
        )
        return _save_registry_and_report(registry_path, registry, pattern_id, out, EXIT_USAGE)

    pattern = _find_pattern(root, pattern_id, flow=args.flow)
    criteria = AdmissionCriteria(
        min_occurrences=args.min,
        min_rounds=args.min_rounds,
    )
    decision = evaluate_admission(evidence, criteria=criteria, pattern=pattern)
    if not decision.admitted:
        registry[pattern_id] = RegistryEntry(
            status="rejected",
            target=args.target,
            evidence=evidence,
            rejection_reasons=decision.reasons,
        )
        return _save_registry_and_report(registry_path, registry, pattern_id, out, EXIT_USAGE)

    registry[pattern_id] = RegistryEntry(
        status="promoted",
        target=args.target,
        evidence=evidence,
    )
    return _save_registry_and_report(registry_path, registry, pattern_id, out, EXIT_OK)


def _save_registry_and_report(
    registry_path: Path,
    registry: Registry,
    pattern_id: str,
    out: Callable[[str], None],
    exit_code: int,
) -> int:
    try:
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(registry_path, render_registry(registry))
    except OSError as exc:
        print(f"herdr-orq drain-patterns: cannot write {registry_path}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    entry = registry[pattern_id]
    target = f" -> {entry.target}" if entry.target else ""
    if entry.status == "rejected":
        reasons = "; ".join(entry.rejection_reasons) or "admission criteria not met"
        out(f"herdr-orq drain-patterns: {pattern_id} rejected{target}: {reasons} ({registry_path})")
    else:
        out(f"herdr-orq drain-patterns: {pattern_id} {entry.status}{target} ({registry_path})")
    return exit_code


def _find_pattern(root: Path, pattern_id: str, *, flow: str | None) -> DrainPattern | None:
    findings = load_archived_findings(root, flow=flow)
    if not findings:
        return None
    report = mine_drain_patterns(findings, min_count=1)
    for pattern in report.patterns:
        if pattern.pattern_id == pattern_id:
            return pattern
    return None


def _collect_evidence(args: argparse.Namespace) -> tuple[EvidenceCheck | None, str | None]:
    evidence_json = getattr(args, "evidence_json", None)
    evidence_cmd = getattr(args, "evidence_cmd", None)
    if evidence_json and evidence_cmd:
        return None, "provide either --evidence-json or --evidence-cmd, not both"
    if evidence_json:
        return _collect_evidence_json(str(evidence_json))
    if not evidence_cmd:
        return None, None
    return _collect_evidence_cmd(args, str(evidence_cmd))


def _collect_evidence_json(path_str: str) -> tuple[EvidenceCheck | None, str | None]:
    try:
        raw = json.loads(Path(path_str).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"cannot read --evidence-json {path_str}: {exc}"
    parsed = parse_evidence(raw)
    if parsed is None:
        return None, f"invalid evidence payload in {path_str}"
    return parsed, None


def _collect_evidence_cmd(
    args: argparse.Namespace, evidence_cmd: str
) -> tuple[EvidenceCheck | None, str | None]:
    without_dir = getattr(args, "without_fix_dir", None)
    with_dir = getattr(args, "with_fix_dir", None)
    if not without_dir or not with_dir:
        return None, "--evidence-cmd requires both --without-fix-dir and --with-fix-dir"
    try:
        argv = shlex.split(evidence_cmd)
    except ValueError as exc:
        return None, f"invalid --evidence-cmd quoting: {exc}"
    if not argv:
        return None, "--evidence-cmd cannot be empty"
    timeout_s = float(getattr(args, "evidence_timeout", EVIDENCE_TIMEOUT_S))
    baseline_raw = getattr(args, "baseline_dir", None)
    return _execute_evidence_runs(
        evidence_cmd,
        argv,
        (Path(without_dir), Path(with_dir), Path(baseline_raw) if baseline_raw else None),
        timeout_s,
    )


def _execute_evidence_runs(
    evidence_cmd: str,
    argv: list[str],
    dirs: tuple[Path, Path, Path | None],
    timeout_s: float,
) -> tuple[EvidenceCheck | None, str | None]:
    without_dir, with_dir, baseline_dir = dirs
    rc_without, err_without = _run_check_in_dir(argv, without_dir, timeout_s)
    if err_without is not None:
        return None, f"without-fix check error: {err_without}"
    rc_with, err_with = _run_check_in_dir(argv, with_dir, timeout_s)
    if err_with is not None:
        return None, f"with-fix check error: {err_with}"
    baseline_fp = 0
    if baseline_dir is not None:
        rc_base, err_base = _run_check_in_dir(argv, baseline_dir, timeout_s)
        if err_base is not None:
            return None, f"baseline check error: {err_base}"
        baseline_fp = 0 if rc_base == 0 else 1
    return (
        EvidenceCheck(
            command=evidence_cmd,
            failed_without_fix=(rc_without != 0),
            passed_with_fix=(rc_with == 0),
            deterministic=True,
            baseline_false_positives=baseline_fp,
            exit_code_without_fix=rc_without,
            exit_code_with_fix=rc_with,
        ),
        None,
    )


def _run_check_in_dir(argv: list[str], cwd: Path, timeout_s: float) -> tuple[int, str | None]:
    if not cwd.is_dir():
        return -1, f"directory not found: {cwd}"
    try:
        proc = subprocess.run(  # noqa: S603 (argv split explicitly, no shell)
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)
    return proc.returncode, None


def _registry_path(args: argparse.Namespace, root: Path, env: Mapping[str, str]) -> Path:
    if args.registry:
        return Path(args.registry).expanduser()
    if env.get(REGISTRY_ENV):
        return Path(env[REGISTRY_ENV]).expanduser()
    return root.parent / "drain-patterns-registry.json"


def _read_registry(path: Path) -> Registry:
    try:
        return parse_registry(path.read_text(encoding="utf-8"))
    except OSError:
        return {}


def load_pr_review_comments(repo: str) -> tuple[list[ArchivedFinding], str | None]:
    """Human review comments on the pull requests of repo, read-only; a note if unavailable.

    Missing gh, no login, offline, or a repository that is not on GitHub only produce a
    note: the archived findings are still mined.
    """
    if repo.count("/") != 1 or not all(part.strip() for part in repo.split("/")):
        return [], f"--pr-comments {repo}: expected OWNER/REPO"
    argv = ["gh", "api", "--paginate", f"repos/{repo}/pulls/comments?per_page=100"]
    try:
        proc = subprocess.run(  # noqa: S603 (fixed argv, no shell)
            argv,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        reason = "gh not found" if isinstance(exc, FileNotFoundError) else f"gh failed ({exc})"
        return [], f"--pr-comments {repo}: {reason}; PR review comments skipped"
    if proc.returncode != 0:
        detail = " ".join(proc.stderr.split())[:200] or f"exit {proc.returncode}"
        return [], f"--pr-comments {repo}: gh api failed: {detail}; PR review comments skipped"
    rows = _json_pages(proc.stdout)
    if rows is None:
        return [], f"--pr-comments {repo}: unexpected gh output; PR review comments skipped"
    findings: list[ArchivedFinding] = []
    for row in rows:
        body = row.get("body")
        if not isinstance(body, str) or not body.strip():
            continue
        user = row.get("user")
        if isinstance(user, dict) and cast("dict[str, object]", user).get("type") == "Bot":
            continue
        comment_id = row.get("id")
        path = row.get("path")
        prefix = f"{path}: " if isinstance(path, str) and path else ""
        findings.append(
            parse_archived_finding(
                repo.split("/", 1)[1],
                "pr-review",
                f"pr-review-{comment_id}.md",
                prefix + body,
            )
        )
    return findings, None


def _json_pages(text: str) -> list[dict[str, object]] | None:
    """Rows of one JSON array, or of several arrays gh api --paginate prints in a row."""
    decoder = json.JSONDecoder()
    rows: list[dict[str, object]] = []
    index = 0
    while True:
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            return rows
        try:
            page, index = decoder.raw_decode(text, index)
        except ValueError:
            return None
        if not isinstance(page, list):
            return None
        rows.extend(
            cast("dict[str, object]", row)
            for row in cast("list[object]", page)
            if isinstance(row, dict)
        )


def load_archived_findings(root: Path, flow: str | None = None) -> tuple[ArchivedFinding, ...]:
    """Every archived finding under root, optionally only one flow, sorted."""
    if not root.is_dir():
        return ()
    findings: list[ArchivedFinding] = []
    for flow_dir in _flow_dirs(root, flow):
        flow_name = flow_dir.relative_to(root).as_posix()
        archive = flow_dir / "archive"
        if not archive.is_dir():
            continue
        findings.extend(_read_markdown(flow_name, "archive", archive.glob("*.md")))
        for round_dir in _round_dirs(archive):
            findings.extend(_read_markdown(flow_name, round_dir.name, round_dir.glob("*.md")))
    return tuple(sorted(findings, key=lambda f: (f.flow, f.round_name, f.filename)))


def render_drain_patterns(report: DrainPatternsReport, *, flow: str | None = None) -> str:
    scope = f"flow {flow}" if flow else "all flows"
    extra = ""
    if report.ignored_noise:
        extra += f", {report.ignored_noise} noise finding(s) ignored"
    if report.hidden_resolved:
        extra += f", {report.hidden_resolved} promoted/dismissed pattern(s) hidden"
    if report.total_findings == 0:
        return f"herdr-orq drain-patterns: no archived findings ({scope}){extra}"
    if not report.patterns:
        return (
            f"herdr-orq drain-patterns: {report.total_findings} finding(s) in {scope}, "
            f"no repeated pattern at min {report.min_count}{extra}"
        )
    lines = [
        f"herdr-orq drain-patterns: {report.total_findings} finding(s) in {scope}, "
        f"{len(report.patterns)} pattern(s) at min {report.min_count}{extra}"
    ]
    current_repo: str | None = None
    for pattern in report.patterns:
        if pattern.repo != current_repo:
            current_repo = pattern.repo
            lines.append(f"repo {current_repo}:")
        flows = ", ".join(pattern.flows) or "-"
        severities = ", ".join(pattern.severities) or "-"
        lines += [
            f"  {pattern.count}x  [{pattern.category}] {pattern.key}  "
            f"flows: {flows}  severities: {severities}  id: {pattern.pattern_id}",
            f"    sample: {pattern.sample}",
            f"    promote {pattern.suggestion.kind}: {pattern.suggestion.rule_hint} "
            f"- {pattern.suggestion.rationale}",
        ]
    if report.rejected:
        lines.append(f"rejected ({len(report.rejected)}):")
        for pid, entry in report.rejected:
            reasons = "; ".join(entry.rejection_reasons) or "admission criteria not met"
            lines.append(f"  {pid}: {reasons}")
    return "\n".join(lines)


def _flow_dirs(root: Path, flow: str | None) -> list[Path]:
    if flow is not None:
        candidate = root / flow
        try:
            candidate.resolve().relative_to(root.resolve())
        except OSError, ValueError:
            return []
        return [candidate] if candidate.is_dir() else []
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    return sorted(p for p in entries if p.is_dir() and not p.name.startswith("."))


def _round_dirs(archive: Path) -> list[Path]:
    """Every archived batch: rounds (round-N, rN), resets (reset-<stamp>) and late issues
    (issues). Reset and late findings are often the unresolved ones."""
    try:
        entries = list(archive.iterdir())
    except OSError:
        return []
    batches = [path for path in entries if path.is_dir() and not path.name.startswith(".")]
    return sorted(batches, key=lambda path: path.name)


def _read_markdown(flow: str, round_name: str, paths: Iterable[Path]) -> list[ArchivedFinding]:
    findings: list[ArchivedFinding] = []
    for path in sorted(paths, key=lambda p: p.name):
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        findings.append(parse_archived_finding(flow, round_name, path.name, content))
    return findings


def _positive(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        msg = f"must be a whole number, got {raw!r}"
        raise argparse.ArgumentTypeError(msg) from None
    if value < 1:
        msg = f"must be 1 or more, got {value}"
        raise argparse.ArgumentTypeError(msg)
    return value

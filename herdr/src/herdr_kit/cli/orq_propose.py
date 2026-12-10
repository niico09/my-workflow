"""``herdr-orq propose --out DIR [--harness DIR] [--parent DIR] [--model M] [--pi-model M]
[--json]``: write a candidate harness whose templates an LLM rewrote from mined failures.

The source harness is selected like everywhere else (``--harness``, else
``$HERDR_HARNESS``, else the bundled one); its id picks its failure group from every
run's journal (see :mod:`herdr_kit.cli.orq_failures`). The planner's LLM proposes new
texts for the evolvable templates of the failure kinds that occurred (see
:mod:`herdr_kit.orchestration.domain.harness_proposal`); the candidate is the source
copied with those templates replaced and its version bumped, written to ``--out`` only
once it loads. Nothing is promoted: a human reviews the diff, runs the candidate and
lets ``herdr-orq gate`` compare it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.adapters.claude_cli_runner import DEFAULT_MODEL
from herdr_kit.adapters.fs_harness import (
    load_harness,
    refuse_existing,
    selected_harness_dir,
    write_harness_variant,
)
from herdr_kit.cli.exit_codes import EXIT_OK
from herdr_kit.cli.orq_failures import load_journals
from herdr_kit.flow.domain.impossible import mask_secrets
from herdr_kit.orchestration.application.propose_harness import ProposeHarness

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

    from herdr_kit.adapters.fs_run_store import FilesystemRunStore
    from herdr_kit.cli.orq_report import SubParsers
    from herdr_kit.shared.ports.agent_runner import AgentRunner

PROG = "herdr-orq"
RUNS_DIR = Path(".herdr") / "runs"


def add_propose_parser(commands: SubParsers) -> None:
    """Register the ``propose`` subcommand on herdr-orq's subparsers."""
    propose = commands.add_parser(
        "propose",
        help="write a candidate harness whose templates the LLM rewrote from the "
        "selected harness's mined failures (review it, run it, then gate it)",
    )
    propose.add_argument(
        "--out", metavar="DIR", required=True, help="new harness directory (must not exist)"
    )
    propose.add_argument(
        "--harness",
        metavar="DIR",
        help="source harness directory; default: $HERDR_HARNESS, else the bundled one",
    )
    propose.add_argument("--parent", default=".", help="parent directory (default: .)")
    propose.add_argument(
        "--model", default=DEFAULT_MODEL, help=f"Claude model (default {DEFAULT_MODEL})"
    )
    propose.add_argument("--pi-model", help="pi model pattern for the fallback (default: pi's)")
    propose.add_argument("--json", action="store_true", help="print one JSON object")


def run_propose(  # noqa: PLR0913 (keyword-only collaborators, injected for tests)
    store: FilesystemRunStore,
    args: argparse.Namespace,
    *,
    parent: Path,
    environ: Mapping[str, str],
    runner: AgentRunner,
    out: Callable[[str], None] = print,
) -> int:
    """Write the candidate and print what was written and what to do next.

    Raises:
        HarnessError: ``--out`` exists (checked before the LLM), or a harness is invalid.
        NothingToProposeError: the source harness has no failures in the journals.
        ProposalError: the LLM's answer cannot become a harness (nothing is written).
        AgentRunnerError: the LLM backend failed.
    """
    target = Path(args.out).expanduser().resolve()
    refuse_existing(target)
    with selected_harness_dir(args.harness, environ) as source:
        harness = load_harness(source)
        read_impossible = _impossible_reader(parent / RUNS_DIR)
        outcome = ProposeHarness(runner, read_impossible, str(parent)).propose(
            harness, load_journals(store).readable
        )
        candidate = write_harness_variant(
            source, target, version=outcome.version, texts=outcome.proposal.templates
        )
        written = WrittenCandidate(
            harness=str(candidate.id),
            source=str(outcome.source),
            source_dir=str(source),
            out=str(target),
            changed=tuple(sorted(outcome.proposal.templates)),
            rationale=mask_secrets(outcome.proposal.rationale),
        )
    out(
        json.dumps(written.to_document(), indent=1, ensure_ascii=False)
        if args.json
        else written.render()
    )
    return EXIT_OK


def _impossible_reader(runs_root: Path) -> Callable[[str], str | None]:
    """Reads an ``IMPOSSIBLE`` file only from inside the parent's run folders: a journal
    could name any path, and the text goes to an LLM."""
    root = runs_root.resolve()

    def read(locator: str) -> str | None:
        path = Path(locator).resolve()
        if not path.is_relative_to(root):
            return None
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    return read


@dataclass(frozen=True, slots=True)
class WrittenCandidate:
    """What ``propose`` wrote, and the human's next steps (nothing is promoted)."""

    harness: str
    source: str
    source_dir: str
    out: str
    changed: tuple[str, ...]
    rationale: str

    @property
    def next_steps(self) -> tuple[str, str, str]:
        """Review the diff, run the candidate, then gate it against the source."""
        return (
            f"diff -r {self.source_dir} {self.out}",
            f'{PROG} run "<task>" --harness {self.out}',
            f"{PROG} gate --baseline {self.source} --candidate {self.harness}",
        )

    def to_document(self) -> dict[str, object]:
        return {
            "harness": self.harness,
            "source": self.source,
            "source_dir": self.source_dir,
            "out": self.out,
            "changed": list(self.changed),
            "rationale": self.rationale,
            "next": list(self.next_steps),
        }

    def render(self) -> str:
        review, run, gate = self.next_steps
        return "\n".join(
            [
                f"{PROG} propose: wrote {self.harness} to {self.out}",
                f"  from: {self.source}",
                f"  changed: {', '.join(self.changed)}",
                f"  rationale: {self.rationale}",
                "next (nothing is promoted automatically):",
                f"  review: {review}",
                f"  run:    {run}",
                f"  gate:   {gate}",
            ]
        )

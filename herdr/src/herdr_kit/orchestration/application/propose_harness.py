"""``ProposeHarness``: ask an LLM to rewrite a harness's templates from its mined failures.

It mines the run journals for the selected harness id (the same mining as ``herdr-orq
failures``), picks the evolvable templates of the failure kinds that occurred, sends the
meta-prompt (failure report, masked ``IMPOSSIBLE`` excerpts, target templates) and
validates the answer. It writes nothing: the caller decides where the candidate goes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from herdr_kit.harness.domain.harness import HarnessError
from herdr_kit.orchestration.domain.failure_mining import mine_failures
from herdr_kit.orchestration.domain.harness_proposal import (
    HarnessProposal,
    ImpossibleExcerpt,
    ProposalError,
    TargetTemplate,
    build_proposal_prompt,
    bump_version,
    impossible_locators,
    parse_proposal,
    target_keys,
)
from herdr_kit.shared.ports.agent_runner import AgentOutputInvalid, AgentRequest, ToolPolicy

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from herdr_kit.harness.domain.harness import Harness, HarnessId
    from herdr_kit.orchestration.domain.failure_mining import HarnessFailures, RunJournal
    from herdr_kit.shared.ports.agent_runner import AgentRunner


class NothingToProposeError(Exception):
    """The harness has no failure in the journals that maps to a template it has."""


@dataclass(frozen=True, slots=True)
class ProposalOutcome:
    """A validated proposal for the source harness, and the version its candidate gets."""

    source: HarnessId
    version: str
    proposal: HarnessProposal


class ProposeHarness:
    """One LLM call per proposal; ``read_impossible`` returns a capped task's
    ``IMPOSSIBLE`` file text by locator, or ``None`` when it cannot be read."""

    def __init__(
        self, runner: AgentRunner, read_impossible: Callable[[str], str | None], cwd: str
    ) -> None:
        self._runner = runner
        self._read_impossible = read_impossible
        self._cwd = cwd

    def propose(self, harness: Harness, runs: Iterable[RunJournal]) -> ProposalOutcome:
        """Raises:
        NothingToProposeError: no failure to learn from (the LLM is not called).
        ProposalError: the answer is not JSON or breaks the proposal's contract.
        AgentRunnerError: the LLM backend failed.
        """
        source = str(harness.id)
        group = next(iter(mine_failures(runs, harness=source).groups), None)
        targets = () if group is None else self._targets(harness, group)
        if group is None or not targets:
            raise NothingToProposeError(f"nothing to propose: no failures of harness {source}")
        excerpts = tuple(
            ImpossibleExcerpt.of(locator, text)
            for locator in impossible_locators(group)
            if (text := self._read_impossible(locator)) is not None
        )
        prompt = build_proposal_prompt(group, targets, excerpts)
        result = self._runner.run(AgentRequest(prompt, self._cwd, ToolPolicy.NONE))
        try:
            payload = result.json_payload()
        except AgentOutputInvalid:
            raise ProposalError(f"proposal: the {result.backend} answer is not JSON") from None
        return ProposalOutcome(
            harness.id, bump_version(harness.id.version), parse_proposal(payload, targets)
        )

    @staticmethod
    def _targets(harness: Harness, group: HarnessFailures) -> tuple[TargetTemplate, ...]:
        """The evolvable templates this harness has (a custom harness may lack some)."""
        found: list[TargetTemplate] = []
        for key in target_keys(group):
            try:
                template = harness.template(key)
            except HarnessError:
                continue
            found.append(TargetTemplate(key, template.text, template.placeholders))
        return tuple(found)

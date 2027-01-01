"""``PlanTask``: turn an owner's task into a validated plan with one agent run.

The planner gets everything inline (manifest, digests, doc summaries, the parent's goals and
principles, naming limits and the answer's JSON schema). Its answer is parsed
(a fenced ```json block is fine), shape-checked with pydantic and validated with
:func:`validate_plan`. An answer that
fails any of the three is sent back once with its violations; a second failure raises
:class:`PlanRejectedError`. Backend failures (:class:`AgentRunnerError`) propagate:
falling back between backends is the runner's job, not the planner's.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from pydantic import ValidationError

from herdr_kit.flow.domain.flow_key import slugify
from herdr_kit.planning.application.answer import PlanAnswer
from herdr_kit.planning.application.guidance import load_guidance
from herdr_kit.planning.application.prompts import (
    PLANNING_TEMPLATES,
    PlanningMaterial,
    planning_prompt,
    repair_prompt,
)
from herdr_kit.planning.domain.naming import placeholder_stem
from herdr_kit.planning.domain.targets import targets_from
from herdr_kit.planning.domain.validation import PlanInvalid, validate_plan
from herdr_kit.shared.ports.agent_runner import (
    AgentOutputInvalid,
    AgentPolicyUnsupported,
    AgentRequest,
    ToolPolicy,
)
from herdr_kit.workspace.domain.file_policy import SECRET_GLOBS

if TYPE_CHECKING:
    from collections.abc import Mapping

    from herdr_kit.flow.domain.config import FlowConfig
    from herdr_kit.harness.domain.harness import Harness
    from herdr_kit.planning.application.ports import ParentContext
    from herdr_kit.planning.domain.plan import Plan
    from herdr_kit.planning.domain.targets import RepoTarget
    from herdr_kit.shared.ports.agent_runner import AgentResult, AgentRunner
    from herdr_kit.workspace.domain.manifest import ParentManifest

TICKET_RE = re.compile(r"^(?P<prefix>[A-Za-z][A-Za-z0-9]+)-(?P<number>\d+)$")
_FENCED_JSON = re.compile(r"```(?:json)?\s*\n(?P<body>.*?)\n```", re.DOTALL)
MAX_ATTEMPTS = 2
"""The first answer plus exactly one repair."""


class PlanningError(Exception):
    """Planning cannot produce a plan; the message says why and what to do."""


class ManifestMissingError(PlanningError):
    """The parent was never profiled by ``herdr-init``."""


class InvalidTicketError(PlanningError):
    """The ticket is not ``KEY-123`` or does not match the repos' commit key prefix."""


class PlanRejectedError(PlanningError):
    """The planner's answer was still invalid after the repair round."""

    def __init__(self, violations: tuple[str, ...]) -> None:
        super().__init__("the planner's answer is invalid: " + "; ".join(violations))
        self.violations = violations


@dataclass(frozen=True, slots=True)
class PlanRequest:
    task: str
    ticket: str | None = None
    explore: bool = False
    """Let the planner read the parent read-only (only on a runner that can deny paths)."""


@dataclass(frozen=True, slots=True)
class PreparedPlanning:
    """A request checked against the parent, with its prompt built."""

    prompt: str
    targets: Mapping[str, RepoTarget]
    branch_prefix: str
    explore: bool
    ticket: str | None = None


@dataclass(frozen=True, slots=True)
class PlanOutcome:
    plan: Plan
    backend: str
    """The backend whose answer became the plan."""
    attempts: int


class Planner(Protocol):
    """Port for planning engines (default :class:`PlanTask` or opt-in adapters like LangGraph)."""

    @property
    def harness_id(self) -> str: ...

    def prepare(self, request: PlanRequest) -> PreparedPlanning: ...

    def plan(self, request: PlanRequest, runner: AgentRunner) -> PlanOutcome: ...

    def run(self, prepared: PreparedPlanning, runner: AgentRunner) -> PlanOutcome: ...


class PlanTask:
    def __init__(
        self,
        context: ParentContext,
        config: FlowConfig | None,
        parent_dir: str,
        harness: Harness,
    ) -> None:
        """Raises :class:`HarnessError` when ``harness`` lacks a planning template."""
        harness.require(PLANNING_TEMPLATES)
        self._context = context
        self._config = config
        self._parent_dir = parent_dir
        self._harness = harness

    @property
    def harness_id(self) -> str:
        """The id of the harness this planner renders its prompts from."""
        return str(self._harness.id)

    def prepare(self, request: PlanRequest) -> PreparedPlanning:
        """Everything about ``request`` that needs no agent: fails fast before a run.

        Raises:
            ManifestMissingError: no ``.herdr/manifest.json`` under the parent.
            InvalidTicketError: see :func:`branch_prefix`.
            ConfigError: herdr-flow's entry for a repo is invalid.
            DocumentUnreadableError: the parent's goals or principles cannot be read.
        """
        manifest = self._context.load_manifest()
        if manifest is None:
            raise ManifestMissingError(
                f"{self._parent_dir} has no .herdr/manifest.json: run herdr-init there first"
            )
        targets = targets_from(manifest, self._config, self._parent_dir)
        prefix = branch_prefix(request.ticket, targets)
        prompt = planning_prompt(self._material(request, manifest, targets, prefix), self._harness)
        return PreparedPlanning(prompt, targets, prefix, request.explore, request.ticket)

    def plan(self, request: PlanRequest, runner: AgentRunner) -> PlanOutcome:
        """:meth:`prepare` then :meth:`run`; raises what either raises."""
        return self.run(self.prepare(request), runner)

    def run(self, prepared: PreparedPlanning, runner: AgentRunner) -> PlanOutcome:
        """Ask ``runner`` for the plan, with one repair round.

        Raises:
            PlanRejectedError: two invalid answers in a row.
            AgentRunnerError: the backend failed.
        """
        current = prepared.prompt
        violations: tuple[str, ...] = ()
        for attempt in range(1, MAX_ATTEMPTS + 1):
            result = self.invoke_runner(current, prepared.explore, runner)
            try:
                plan = self.parse_and_validate(result, prepared)
            except PlanInvalid as exc:
                violations = exc.violations
            else:
                return PlanOutcome(plan, result.backend, attempt)
            current = self.build_repair_prompt(prepared, result.text, violations)
        raise PlanRejectedError(violations)

    def invoke_runner(self, prompt: str, explore: bool, runner: AgentRunner) -> AgentResult:
        """Invoke ``runner`` with the same path-deny / fallback policy as default planning."""
        return self._run(prompt, explore, runner)

    def parse_and_validate(self, result: AgentResult, prepared: PreparedPlanning) -> Plan:
        """Parse and validate an agent's plan answer; raises :class:`PlanInvalid`."""
        answer = _parse(result).to_plan(prepared.branch_prefix)
        return validate_plan(answer, prepared.targets, ticket=prepared.ticket)

    def build_repair_prompt(
        self, prepared: PreparedPlanning, raw_text: str, violations: tuple[str, ...]
    ) -> str:
        """Render the repair prompt after a :class:`PlanInvalid` answer."""
        return repair_prompt(self._harness, prepared.prompt, raw_text, violations)

    def _material(
        self,
        request: PlanRequest,
        manifest: ParentManifest,
        targets: Mapping[str, RepoTarget],
        prefix: str,
    ) -> PlanningMaterial:
        digests = {
            key: text
            for key, target in targets.items()
            if (text := self._context.read_digest(target.profile.digest_path))
        }
        return PlanningMaterial(
            request.task,
            targets,
            digests,
            manifest.docs,
            prefix,
            request.explore,
            placeholder_stem(request.ticket),
            load_guidance(self._context),
        )

    def _run(self, prompt: str, explore: bool, runner: AgentRunner) -> AgentResult:
        tool_less = AgentRequest(prompt, self._parent_dir)
        if not (explore and runner.supports_path_denies):
            return runner.run(tool_less)
        read_only = AgentRequest(
            prompt, self._parent_dir, tools=ToolPolicy.READ_ONLY, denied_paths=SECRET_GLOBS
        )
        try:
            return runner.run(read_only)
        except AgentPolicyUnsupported:
            # The runner fell back mid-request to a backend that cannot deny paths.
            return runner.run(tool_less)


def branch_prefix(ticket: str | None, targets: Mapping[str, RepoTarget]) -> str:
    """``acme-123-`` for ticket ``ACME-123`` when the plannable repos use commit key
    prefix ``ACME``; empty without a ticket or without a configured prefix.

    Raises:
        InvalidTicketError: the ticket is not ``KEY-123``, or its key is not the
            configured prefix.
    """
    if ticket is None:
        return ""
    match = TICKET_RE.match(ticket.strip())
    if match is None:
        raise InvalidTicketError(f"ticket {ticket!r} is not of the form KEY-123")
    prefixes = sorted(
        {t.commit_key_prefix for t in targets.values() if t.registrable and t.commit_key_prefix}
    )
    if not prefixes:
        return ""
    if match.group("prefix").upper() not in prefixes:
        raise InvalidTicketError(
            f"ticket {ticket!r} does not match the repos' commit key prefix ({', '.join(prefixes)})"
        )
    return f"{slugify(ticket)}-"


def _parse(result: AgentResult) -> PlanAnswer:
    """The answer's plan shape.

    Raises:
        PlanInvalid: the answer is not JSON or not the expected shape.
    """
    try:
        payload = _payload(result)
        return PlanAnswer.model_validate(payload)
    except AgentOutputInvalid as exc:
        raise PlanInvalid((str(exc),)) from exc
    except ValidationError as exc:
        raise PlanInvalid(
            tuple(
                f"{'.'.join(str(p) for p in error['loc']) or 'answer'}: {error['msg']}"
                for error in exc.errors()
            )
        ) from exc


def _payload(result: AgentResult) -> object:
    try:
        return result.json_payload()
    except AgentOutputInvalid:
        fenced = _FENCED_JSON.search(result.text)
        if fenced is None:
            raise
        try:
            return json.loads(fenced.group("body"))
        except json.JSONDecodeError as exc:
            raise AgentOutputInvalid(f"{result.backend}: answer is not JSON: {exc}") from exc

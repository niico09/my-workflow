"""Flow keys ``repo[@branch][#instance]`` and the agent names a key owns.

A flow key names one findings relay. The branch part names the flow's own worktree,
the instance part a second parallel flow over the same checkout; either one becomes a
suffix on every agent name the flow drives, so parallel flows never share an agent.

A flow may instead be armed with an explicit *agent suffix* (``arm --agent-suffix``):
its agents are then ``<worker>-<suffix>``/``<gate>-<suffix>`` whatever the branch, so a
long descriptive branch never hits herdr's name limit.

Known quirk, kept on purpose: the raw key (including any ``/`` in the branch) is also
the flow's state directory name, so ``repo@feat/x`` stores its state in a nested
``repo@feat/x`` directory. Callers that generate keys should prefer slash-free branches.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from herdr_kit.flow.domain.errors import AgentNameTooLongError, InvalidAgentSuffixError

if TYPE_CHECKING:
    from collections.abc import Mapping

MAX_AGENT_NAME = 32
"""herdr's limit on agent names."""
KEY_SEP_BRANCH = "@"
KEY_SEP_INSTANCE = "#"
_NOT_SLUG = re.compile(r"[^a-z0-9]+")
_AGENT_SUFFIX = re.compile(r"^[a-z0-9]+$")


def slugify(text: str) -> str:
    """Lowercase ``text`` and collapse every run of non ``[a-z0-9]`` into one dash."""
    return _NOT_SLUG.sub("-", text.lower()).strip("-")


@dataclass(frozen=True, slots=True)
class FlowKey:
    """A parsed flow key.

    ``branch`` and ``instance`` are slugs (what agent names use); ``branch_raw`` is the
    branch as typed, which is what git and herdr worktrees are asked for.
    """

    raw: str
    repo: str
    branch_raw: str
    branch: str
    instance: str

    @classmethod
    def parse(cls, key: str) -> FlowKey:
        """Split ``key`` on the first ``#`` (instance), then on the first ``@`` (branch)."""
        base_part, _, instance_part = key.partition(KEY_SEP_INSTANCE)
        repo, _, branch_part = base_part.partition(KEY_SEP_BRANCH)
        return cls(
            raw=key,
            repo=repo.strip(),
            branch_raw=branch_part.strip(),
            branch=slugify(branch_part),
            instance=slugify(instance_part),
        )

    @property
    def suffix(self) -> str:
        """``-<branch>-<instance>`` for the parts present; empty for a plain repo key."""
        return "".join(f"-{part}" for part in (self.branch, self.instance) if part)


@dataclass(frozen=True, slots=True)
class FlowAgents:
    """The exact agent names one flow key drives: its worker and its review gates."""

    worker: str
    gates: tuple[tuple[str, str], ...]

    def gates_by_role(self) -> dict[str, str]:
        """``role -> agent name`` in configuration order."""
        return dict(self.gates)


def branch_budget(worker: str, gates: Mapping[str, str]) -> int:
    """How many characters a flow suffix (``<branch>[-<instance>]``, without its leading
    dash) may have so that every agent name stays within :data:`MAX_AGENT_NAME`."""
    longest = max([len(worker), *(len(agent) for agent in gates.values())])
    return MAX_AGENT_NAME - longest - 1


def validate_agent_suffix(suffix: str) -> str:
    """Return ``suffix`` when it is lowercase ``[a-z0-9]+``.

    Raises:
        InvalidAgentSuffixError: anything else (dashes included: the suffix is joined
            to the agent name with exactly one dash).
    """
    if not _AGENT_SUFFIX.match(suffix):
        raise InvalidAgentSuffixError(
            f"agent suffix {suffix!r} must be lowercase letters and digits only ([a-z0-9]+)"
        )
    return suffix


def resolve_agents(
    key: FlowKey, worker: str, gates: Mapping[str, str], agent_suffix: str | None = None
) -> FlowAgents:
    """Apply ``key``'s suffix, or the explicit ``agent_suffix``, to the base agent names.

    Raises:
        InvalidAgentSuffixError: ``agent_suffix`` is not ``[a-z0-9]+``.
        AgentNameTooLongError: a suffixed name would exceed :data:`MAX_AGENT_NAME`.
            Names are never truncated: two branches that differ only past the cut would
            silently share one agent and one set of panes.
    """
    if agent_suffix is not None:
        suffix = f"-{validate_agent_suffix(agent_suffix)}"
        subject, advice = f"agent suffix {agent_suffix!r}", "Use a shorter agent suffix"
    else:
        suffix = key.suffix
        subject, advice = f"flow key {key.raw!r}", "Use a shorter branch"
    if not suffix:
        return FlowAgents(worker, tuple(gates.items()))
    longest = max([len(worker), *(len(agent) for agent in gates.values())])
    budget = branch_budget(worker, gates)
    if len(suffix) - 1 > budget:
        raise AgentNameTooLongError(
            f"{subject}: agent names would exceed herdr's {MAX_AGENT_NAME}-char "
            f"limit ({longest} for {worker!r} + {len(suffix)} for {suffix!r}). "
            f"The suffix has {budget} characters available. {advice}, "
            "or shorter agent names in flow.json."
        )
    return FlowAgents(
        worker + suffix, tuple((role, agent + suffix) for role, agent in gates.items())
    )

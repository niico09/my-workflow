"""Port to a headless coding agent (Claude Code, pi): one prompt in, one answer out.

The runner only transports text. Callers that expect JSON parse it with
:meth:`AgentResult.json_payload` and validate the shape themselves (pydantic models).

Failures are typed so a caller can react to the cause, not to a message:
:class:`AgentQuotaExceeded` is the only one a fallback may switch backends on.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

_FENCED = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n(?P<body>.*)\n```\s*$", re.DOTALL)


class AgentRunnerError(Exception):
    """The agent run failed; the message says which backend and why."""


class AgentQuotaExceeded(AgentRunnerError):  # noqa: N818 (the names describe the condition)
    """The backend refused because a usage quota or rate limit is exhausted."""


class AgentOutputInvalid(AgentRunnerError):  # noqa: N818 (the names describe the condition)
    """The backend answered, but not in the shape the caller (or the adapter) expects."""


class AgentUnavailable(AgentRunnerError):  # noqa: N818 (the names describe the condition)
    """The backend cannot run at all (its executable is not on PATH)."""


class AgentSandboxUnavailable(AgentUnavailable):
    """The sandbox the agent must run in cannot be set up or did not start; the agent did
    not run (never retried without it)."""


class AgentPolicyUnsupported(AgentRunnerError):  # noqa: N818 (the names describe the condition)
    """The backend cannot enforce the tool or path policy the request asks for."""


class ToolPolicy(StrEnum):
    """Which tools the agent may use while answering."""

    NONE = "none"
    """No tools: the answer comes from the prompt alone."""
    READ_ONLY = "read_only"
    """Read, list and search files under ``cwd``; never write, never run commands."""
    FULL = "full"
    """Read, write and edit files and run commands under ``cwd`` (an executor, such as
    the E2E agent in a throwaway worktree). Backends that cannot sandbox it refuse."""


@dataclass(frozen=True, slots=True)
class AgentRequest:
    """One headless run.

    ``denied_paths`` are gitignore-style globs (relative to ``cwd``) the agent must not
    read even with :attr:`ToolPolicy.READ_ONLY`. A backend that cannot enforce them
    raises :class:`AgentPolicyUnsupported` instead of running unrestricted.
    """

    prompt: str
    cwd: str
    tools: ToolPolicy = ToolPolicy.NONE
    denied_paths: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.prompt.strip():
            raise ValueError("an agent prompt must not be blank")


@dataclass(frozen=True, slots=True)
class AgentUsage:
    """What a backend reports about one call; ``None`` is "the backend did not say"."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    """Only what the backend itself reports (claude: ``total_cost_usd``; pi:
    ``usage.cost.total``); never computed here from a price list."""


@dataclass(frozen=True, slots=True)
class AgentResult:
    """The agent's final answer and what produced it."""

    text: str
    backend: str
    """Which runner answered, e.g. ``claude`` or ``pi``."""
    model: str | None = None
    usage: AgentUsage = field(default_factory=AgentUsage)

    def json_payload(self) -> object:
        """The answer parsed as JSON; a single surrounding Markdown code fence is allowed.

        Raises:
            AgentOutputInvalid: the answer is not JSON.
        """
        text = self.text.strip()
        fenced = _FENCED.match(text)
        if fenced:
            text = fenced.group("body")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise AgentOutputInvalid(f"{self.backend}: answer is not JSON: {exc}") from exc


@dataclass(frozen=True, slots=True)
class AgentCall:
    """One answered call and the job it did (``planner``, ``e2e_brief``...)."""

    role: str
    result: AgentResult


class AgentRunner(Protocol):
    @property
    def backend(self) -> str:
        """Short id of the backend this runner drives (``claude``, ``pi``)."""
        ...

    @property
    def supports_path_denies(self) -> bool:
        """Whether a ``READ_ONLY`` request with ``denied_paths`` can run here.

        Callers ask this instead of inspecting the runner's type, and give a backend
        that cannot deny paths its material in the prompt (``ToolPolicy.NONE``).
        """
        ...

    def run(self, request: AgentRequest) -> AgentResult:
        """Run the request to completion.

        Raises:
            AgentQuotaExceeded: usage quota or rate limit exhausted.
            AgentUnavailable: the backend's executable is missing.
            AgentPolicyUnsupported: the request's policy cannot be enforced.
            AgentOutputInvalid: the backend's output cannot be parsed.
            AgentRunnerError: any other failure (including transient overload).
        """
        ...

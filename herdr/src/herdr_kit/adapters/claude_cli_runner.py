"""Headless Claude Code (``claude -p --output-format json``) as an :class:`AgentRunner`.

Tool policy, enforced by the CLI itself:

* ``NONE``: ``--tools=`` (no built-in tool);
* ``READ_ONLY``: ``--tools=Read,Glob,Grep`` pre-approved with ``--allowedTools``, every
  other tool denied by ``--permission-mode dontAsk``; ``denied_paths`` become
  ``Read(**/<glob>)`` deny rules (Claude applies Read rules to Glob and Grep too);
* ``FULL``: refused with :class:`AgentPolicyUnsupported`; this runner only plans and
  summarizes (pi is the executor).

MCP servers are not loaded (``--strict-mcp-config`` without ``--mcp-config``) and the
session is not persisted. The prompt goes right after ``-p`` because ``--tools`` and
the permission lists are variadic and would swallow a trailing positional argument.
"""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, cast

from herdr_kit.adapters.agent_failures import agent_failure
from herdr_kit.adapters.process import run_process
from herdr_kit.shared.ports.agent_runner import (
    AgentOutputInvalid,
    AgentPolicyUnsupported,
    AgentRequest,
    AgentResult,
    AgentRunnerError,
    AgentUnavailable,
    AgentUsage,
    ToolPolicy,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from herdr_kit.adapters.process import CommandRunner

DEFAULT_MODEL = "opus"
DEFAULT_TIMEOUT_S = 900.0
READ_ONLY_TOOLS = "Read,Glob,Grep"

type Envelope = Mapping[str, object]


class ClaudeCliRunner:
    def __init__(
        self,
        runner: CommandRunner = run_process,
        *,
        model: str = DEFAULT_MODEL,
        executable: str = "claude",
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self._runner = runner
        self._model = model
        self._executable = executable
        self._timeout_s = timeout_s

    @property
    def backend(self) -> str:
        return "claude"

    @property
    def supports_path_denies(self) -> bool:
        """Yes: ``denied_paths`` become ``Read(...)`` deny rules."""
        return True

    def argv(self, request: AgentRequest) -> list[str]:
        argv = [self._executable, "-p", request.prompt, "--model", self._model]
        argv += ["--output-format", "json", "--no-session-persistence", "--strict-mcp-config"]
        argv += ["--permission-mode", "dontAsk"]
        if request.tools is ToolPolicy.NONE:
            return [*argv, "--tools="]
        argv += [f"--tools={READ_ONLY_TOOLS}", f"--allowedTools={READ_ONLY_TOOLS}"]
        if request.denied_paths:
            rules = ",".join(f"Read(**/{glob})" for glob in request.denied_paths)
            argv.append(f"--disallowedTools={rules}")
        return argv

    def run(self, request: AgentRequest) -> AgentResult:
        if request.tools is ToolPolicy.FULL:
            raise AgentPolicyUnsupported("claude: full tools are not offered by this runner")
        try:
            proc = self._runner(self.argv(request), cwd=request.cwd, timeout_s=self._timeout_s)
        except FileNotFoundError as exc:
            raise AgentUnavailable(f"claude: {self._executable!r} is not on PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise AgentRunnerError(f"claude: timed out after {self._timeout_s:g}s") from exc
        envelope = _parse_envelope(proc.stdout)
        if envelope is None:
            if proc.returncode != 0:
                raise agent_failure(self.backend, proc.stderr or proc.stdout)
            raise AgentOutputInvalid("claude: output is not a JSON result envelope")
        return self._result(envelope, proc.returncode)

    def _result(self, envelope: Envelope, returncode: int) -> AgentResult:
        text = envelope.get("result")
        status = envelope.get("api_error_status")
        if envelope.get("is_error") is True or returncode != 0:
            detail = text if isinstance(text, str) and text else str(envelope.get("subtype"))
            raise agent_failure(self.backend, detail, status if isinstance(status, int) else None)
        if not isinstance(text, str):
            raise AgentOutputInvalid("claude: result envelope has no 'result' text")
        return AgentResult(
            text=text, backend=self.backend, model=_model(envelope), usage=_usage(envelope)
        )


def _parse_envelope(stdout: str) -> Envelope | None:
    try:
        document: object = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(document, dict):
        return None
    return cast("Envelope", document)


def _as_mapping(value: object) -> Mapping[str, object]:
    return cast("Mapping[str, object]", value) if isinstance(value, dict) else {}


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _model(envelope: Envelope) -> str | None:
    """The model that wrote most of the answer (``modelUsage`` is keyed by model id)."""
    by_model = _as_mapping(envelope.get("modelUsage"))
    if not by_model:
        return None
    return max(
        by_model, key=lambda name: _int(_as_mapping(by_model[name]).get("outputTokens")) or 0
    )


def _number(value: object) -> float | None:
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return float(cast("float", value)) if is_number else None


def _usage(envelope: Envelope) -> AgentUsage:
    usage = _as_mapping(envelope.get("usage"))
    return AgentUsage(
        _int(usage.get("input_tokens")),
        _int(usage.get("output_tokens")),
        _number(envelope.get("total_cost_usd")),
    )

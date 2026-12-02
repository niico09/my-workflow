"""Headless pi (``pi -p --mode json``) as an :class:`AgentRunner`.

pi prints one JSON event per line; the answer is the last assistant message
(``message_end`` events). Lines that are not JSON objects (extension banners) are
skipped.

Tool policy: ``NONE`` is ``--no-tools``; ``READ_ONLY`` is the allowlist
``--tools read,grep,find,ls`` (pi's read-only built-ins; the allowlist also drops
extension tools); ``FULL`` keeps pi's default tools (read, bash, edit, write). MCP is
always off (``--no-mcp``). pi has no per-path deny rules, so a request with tools and
``denied_paths`` raises :class:`AgentPolicyUnsupported` instead of running with access
to files the caller wants kept away from the model.
The prompt follows ``--`` so a leading ``-`` is never read as an option.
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

DEFAULT_TIMEOUT_S = 900.0
READ_ONLY_TOOLS = "read,grep,find,ls"
_FAILED_STOPS = frozenset({"error", "aborted"})

type Message = Mapping[str, object]


class PiCliRunner:
    def __init__(
        self,
        runner: CommandRunner = run_process,
        *,
        model: str | None = None,
        executable: str = "pi",
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self._runner = runner
        self._model = model
        self._executable = executable
        self._timeout_s = timeout_s

    @property
    def backend(self) -> str:
        return "pi"

    @property
    def supports_path_denies(self) -> bool:
        """No: pi has no per-path deny rules."""
        return False

    def argv(self, request: AgentRequest) -> list[str]:
        argv = [self._executable, "-p", "--mode", "json", "--no-session", "--no-mcp"]
        if request.tools is ToolPolicy.NONE:
            argv.append("--no-tools")
        elif request.tools is ToolPolicy.READ_ONLY:
            argv += ["--tools", READ_ONLY_TOOLS]
        if self._model:
            argv += ["--model", self._model]
        return [*argv, "--", request.prompt]

    def run(self, request: AgentRequest) -> AgentResult:
        if request.tools is not ToolPolicy.NONE and request.denied_paths:
            raise AgentPolicyUnsupported(
                f"pi: cannot enforce denied paths with {request.tools.value} tools "
                "(no per-path deny rules)"
            )
        try:
            proc = self._runner(self.argv(request), cwd=request.cwd, timeout_s=self._timeout_s)
        except FileNotFoundError as exc:
            raise AgentUnavailable(f"pi: {self._executable!r} is not on PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise AgentRunnerError(f"pi: timed out after {self._timeout_s:g}s") from exc
        message = _last_assistant_message(proc.stdout)
        if message is None:
            if proc.returncode != 0:
                raise agent_failure(self.backend, proc.stderr or proc.stdout)
            raise AgentOutputInvalid("pi: no assistant message in the JSON event stream")
        if message.get("stopReason") in _FAILED_STOPS or proc.returncode != 0:
            detail = message.get("errorMessage")
            raise agent_failure(self.backend, detail if isinstance(detail, str) else proc.stderr)
        return AgentResult(
            text=_text(message), backend=self.backend, model=_model(message), usage=_usage(message)
        )


def _as_mapping(value: object) -> Mapping[str, object] | None:
    return cast("Mapping[str, object]", value) if isinstance(value, dict) else None


def _last_assistant_message(stdout: str) -> Message | None:
    last: Message | None = None
    for line in stdout.splitlines():
        try:
            event = _as_mapping(json.loads(line))
        except json.JSONDecodeError:
            continue
        if event is None or event.get("type") != "message_end":
            continue
        message = _as_mapping(event.get("message"))
        if message is not None and message.get("role") == "assistant":
            last = message
    return last


def _text(message: Message) -> str:
    content = message.get("content")
    parts = cast("list[object]", content) if isinstance(content, list) else []
    texts: list[str] = []
    for part in parts:
        item = _as_mapping(part)
        if item is not None and item.get("type") == "text" and isinstance(item.get("text"), str):
            texts.append(cast("str", item["text"]))
    return "".join(texts)


def _model(message: Message) -> str | None:
    provider, model = message.get("provider"), message.get("model")
    if isinstance(provider, str) and isinstance(model, str):
        return f"{provider}/{model}"
    return model if isinstance(model, str) else None


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value: object) -> float | None:
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return float(cast("float", value)) if is_number else None


def _usage(message: Message) -> AgentUsage:
    usage = _as_mapping(message.get("usage")) or {}
    cost = _as_mapping(usage.get("cost")) or {}
    return AgentUsage(
        _int(usage.get("input")), _int(usage.get("output")), _number(cost.get("total"))
    )
